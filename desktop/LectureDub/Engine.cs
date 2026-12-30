using Microsoft.Win32.SafeHandles;
using System.Buffers.Binary;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Windows.Media.Imaging;

namespace LectureDub;

internal sealed class EngineException(string kind, string message) : Exception(message)
{
    public string Kind { get; } = kind;
}

internal sealed record Health(string Version, string Device, long? FreeMib, string[] Missing,
    string[] Models, string Offline, string Verification)
{
    public bool Valid => Version == Engine.Protocol && !string.IsNullOrWhiteSpace(Device) && FreeMib is not < 0 &&
        !string.IsNullOrWhiteSpace(Offline) && Verification is "quick" or "files" or "tree" &&
        Missing != null && !Missing.Any(string.IsNullOrWhiteSpace) &&
        Models != null && !Models.Any(string.IsNullOrWhiteSpace);
}

// A controller may stream progress, then produce exactly one terminal event.
internal sealed class EngineReply<T>(IProgress<EngineEvent>? progress = null)
{
    private T? result;
    private EngineException? failure;
    private bool received;
    public bool Terminal => failure != null || received;

    public void Accept(string line)
    {
        if (Terminal)
            throw new EngineException("protocol", "引擎在结束后仍有输出。");
        var ev = JsonSerializer.Deserialize<EngineEvent>(line, Format.Json);
        if (ev?.Protocol.ValueKind != JsonValueKind.String || !ev.Protocol.ValueEquals(Engine.Protocol))
            throw new EngineException("protocol", "工作站与引擎通信版本不一致，请重新安装同一版本。");
        switch (ev.Event)
        {
            case "result" when ev.Data.ValueKind == JsonValueKind.Object:
                result = ev.Data.Deserialize<T>(Format.Json);
                if (result == null || result is Document doc && !doc.IsValid() ||
                    result is MediaInfo { Valid: false } or MediaInfo { SourceSha256: null } ||
                    result is Health { Valid: false })
                    throw new EngineException("protocol", "引擎返回的数据不完整，已停止载入。");
                received = true;
                break;
            case "error" when !string.IsNullOrWhiteSpace(ev.Kind) && !string.IsNullOrWhiteSpace(ev.Message):
                failure = new EngineException(ev.Kind, ev.Message);
                break;
            case "activity":
                break;
            case "progress" when ev.Total > 0 && ev.Current >= 0 && ev.Current <= ev.Total:
            case "stage":
            case "completed":
            case "started":
                progress?.Report(ev);
                break;
            default:
                throw new EngineException("protocol", "引擎消息格式不符合协议。");
        }
    }

    public T Finish(int code, string tail, CancellationToken cancellation)
    {
        if (failure?.Kind == "interrupted" || cancellation.IsCancellationRequested && !received)
            throw new OperationCanceledException(cancellation);
        if (failure != null) throw failure;
        if (code != 0 || !received)
            throw new EngineException("process", $"引擎退出，代码 {code}。{tail}");
        return result!;
    }
}

internal sealed class Engine(Workspace workspace, string? installation = null)
{
    internal static readonly string Protocol = typeof(Engine).Assembly.GetName().Version!.ToString(3);
    private readonly string home = installation ?? AppContext.BaseDirectory;
    public string Code => Path.Combine(home, "engine");
    public string Python => Path.Combine(home, "python", "python.exe");

    internal ProcessStartInfo StartInfo(string module)
    {
        if (!File.Exists(Python) || !Directory.Exists(Code))
            throw new EngineException("dependency", "安装目录不完整。请重新安装工作站，任务和草稿将保留。");
        var info = new ProcessStartInfo(Python)
        {
            WorkingDirectory = Code,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = new UTF8Encoding(false, true),
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var arg in new[] { "-s", "-B", "-u", "-X", "utf8", "-m", module })
            info.ArgumentList.Add(arg);
        var env = info.Environment;
        foreach (var name in env.Keys.Where(k =>
            k.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase) ||
            k.StartsWith("LECTUREDUB_", StringComparison.OrdinalIgnoreCase) ||
            k.StartsWith("LLAMA_", StringComparison.OrdinalIgnoreCase) ||
            k.StartsWith("GGML_", StringComparison.OrdinalIgnoreCase) ||
            k.StartsWith("CUDA_", StringComparison.OrdinalIgnoreCase) && k != "CUDA_VISIBLE_DEVICES").ToArray())
            env.Remove(name);
        env["PYTHONPATH"] = Path.Combine(workspace.Runtime, "packages");
        env["LECTUREDUB_ZH_HOME"] = workspace.Runtime;
        env["PATH"] = Path.GetDirectoryName(Python) + ";" + Environment.SystemDirectory + ";" +
            Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        return info;
    }

    public Task<T> Request<T>(object request, IProgress<EngineEvent>? progress = null,
        CancellationToken cancellation = default) =>
        Task.Run(async () =>
        {
            cancellation.ThrowIfCancellationRequested();
            var body = JsonSerializer.SerializeToElement(request, Format.Json);
            var packet = JsonSerializer.Serialize(new { protocol = Protocol, request = body });
            if (Encoding.UTF8.GetByteCount(packet) + 2 > 16 * 1024 * 1024)
                throw new EngineException("protocol", "本次工作稿请求超过 16 MiB，未发送。");
            var operation = body.GetProperty("op").GetString();
            bool deep = operation == "health" && body.TryGetProperty("verify", out var verify) && verify.ValueKind == JsonValueKind.True;
            bool extended = operation is "run" or "deliver" || deep;
            var idle = TimeSpan.FromMinutes(extended ? 35 : 5);
            var result = await Exchange<T>(StartInfo("lecturedub_zh.studio"), packet, progress, cancellation,
                idle, TimeSpan.FromSeconds(15));
            if (result is Health health && deep == (health.Verification == "quick"))
                throw new EngineException("protocol", "资源检查范围与请求不符，请重试。");
            return result;
        }, cancellation);

    internal static async Task<T> Exchange<T>(ProcessStartInfo info, string packet,
        IProgress<EngineEvent>? progress, CancellationToken cancellation, TimeSpan idle, TimeSpan grace)
    {
        using var process = Process.Start(info)!;
        // Accessing a redirected stream transfers disposal to us. Release
        // the job first so an early protocol failure also unblocks the readers.
        using var input = process.StandardInput;
        using var output = process.StandardOutput;
        using var error = process.StandardError;
        using var tree = ChildProcesses.Attach(process);
        var diagnostics = Drain(error);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
        using var expire = timeout.Token.Register(tree.Dispose);
        // A last progress event must never extend the grace period for cancellation.
        using var forced = new CancellationTokenSource();
        using var kill = forced.Token.Register(tree.Dispose);
        try
        {
            using (var sending = CancellationTokenSource.CreateLinkedTokenSource(timeout.Token, cancellation))
                await input.WriteLineAsync(packet.AsMemory(), sending.Token);
            timeout.CancelAfter(idle);
            using var cancel = cancellation.Register(() =>
            {
                forced.CancelAfter(grace);
                try { input.Close(); } catch (IOException) { }
            });
            var reply = new EngineReply<T>(progress);
            await foreach (var line in Messages(output, timeout.Token))
            {
                reply.Accept(line);
                timeout.CancelAfter(reply.Terminal ? TimeSpan.FromSeconds(30) : idle);
            }
            await process.WaitForExitAsync(timeout.Token);
            string tail = await diagnostics.WaitAsync(timeout.Token);
            timeout.Token.ThrowIfCancellationRequested();
            return reply.Finish(process.ExitCode, tail, cancellation);
        }
        catch (Exception) when (forced.IsCancellationRequested || timeout.IsCancellationRequested)
        {
            cancellation.ThrowIfCancellationRequested();
            throw new EngineException("timeout", "引擎长时间没有进度，已停止本次请求。请检查磁盘与运行库。");
        }
        catch (Exception ex) when (ex is JsonException or DecoderFallbackException)
        {
            throw new EngineException("protocol", "无法读取引擎的 UTF-8 JSON 消息，请核对安装版本。");
        }
    }

    internal static async IAsyncEnumerable<string> Messages(TextReader reader,
        [EnumeratorCancellation] CancellationToken token, int limit = 32 * 1024 * 1024)
    {
        var tail = new StringBuilder();
        char[] buffer = new char[8192];
        int n;
        while ((n = await reader.ReadAsync(buffer.AsMemory(), token)) > 0)
        {
            int start = 0;
            while (start < n)
            {
                int next = Array.IndexOf(buffer, '\n', start, n - start);
                int count = (next < 0 ? n : next) - start;
                if (tail.Length + count > limit)
                    throw new EngineException("protocol", "引擎消息过大，已停止接收。");
                tail.Append(buffer, start, count);
                if (next < 0) break;
                yield return tail.ToString();
                tail.Clear();
                start = next + 1;
            }
        }
        if (tail.Length != 0)
            throw new EngineException("protocol", "引擎消息中途截断，请重新载入。");
    }

    internal static async Task<string> Drain(StreamReader reader)
    {
        var tail = new StringBuilder();
        char[] buffer = new char[1024];
        int count;
        while ((count = await reader.ReadAsync(buffer)) > 0)
        {
            tail.Append(buffer, 0, count);
            if (tail.Length > 1800) tail.Remove(0, tail.Length - 1800);
        }
        return tail.ToString().Trim();
    }

    // VLC's paused timestamp can change while its native window retains an old
    // keyframe. Read one accurately sought picture, without touching the audio clock.
    public Task<BitmapSource?> Still(string file, int ms, int width, int height, CancellationToken token) =>
        Task.Run<BitmapSource?>(async () =>
        {
            string ffmpeg = Path.Combine(workspace.Runtime, ".tools", "bin", "ffmpeg.exe");
            if (!Workspace.IsLocal(file) || !File.Exists(ffmpeg)) return null;
            var info = new ProcessStartInfo(ffmpeg)
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
                RedirectStandardError = true, WorkingDirectory = Path.GetDirectoryName(ffmpeg)!
            };
            string scale = $"scale=w='min(iw,{width})':h='min(ih,{height})':force_original_aspect_ratio=decrease:reset_sar=1";
            foreach (string arg in new[] {
                "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-ss", FormattableString.Invariant($"{ms / 1000d:F3}"), "-i", file,
                "-map", "0:V:0", "-frames:v", "1", "-filter_threads", "1", "-vf", scale,
                "-c:v", "bmp", "-pix_fmt", "bgr24", "-f", "image2pipe", "pipe:1"
            }) info.ArgumentList.Add(arg);
            token.ThrowIfCancellationRequested();
            using var process = Process.Start(info)!;
            using var output = process.StandardOutput;
            using var error = process.StandardError;
            using var tree = ChildProcesses.Attach(process);
            using var cancel = token.Register(tree.Dispose);
            var errors = Drain(error);
            byte[] frame;
            try
            {
                frame = await ReadStill(output.BaseStream, width, height, token);
                await process.WaitForExitAsync(token);
            }
            finally
            {
                // A rejected frame can leave the producer blocked on stdout.
                tree.Dispose();
                await errors;
            }
            if (process.ExitCode != 0) return null;
            using var data = new MemoryStream(frame, writable: false);
            var image = BitmapFrame.Create(data, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            image.Freeze();
            return image;
        }, token);

    internal static async Task<byte[]> ReadStill(Stream source, int width, int height, CancellationToken token)
    {
        // FFmpeg emits one 24-bit BMP. Bound bfSize by the requested pixel
        // budget before allocating the single backing array, even for a short read.
        var header = new byte[6];
        await source.ReadExactlyAsync(header, token);
        int bytes = BinaryPrimitives.ReadInt32LittleEndian(header.AsSpan(2));
        if (header[0] != 'B' || header[1] != 'M' || bytes < 54 || bytes > ((width * 3L + 3) & ~3L) * height + 4096)
            throw new IOException("预览图片格式或大小异常。");
        var frame = GC.AllocateUninitializedArray<byte>(bytes);
        header.CopyTo(frame, 0);
        await source.ReadExactlyAsync(frame.AsMemory(header.Length), token);
        if (await source.ReadAsync(header, token) != 0) throw new IOException("预览图片包含多余数据。");
        return frame;
    }

    public async Task<Document> Open(Project project) =>
        project.Confirm(await Request<Document>(new { op = "open", project.Input, project.Output }));

    public async Task<Document> Save(Project project, string revision, string track, Cue[] cues) =>
        project.Confirm(await Request<Document>(new { op = "save", project.Input, project.Output, revision, track, cues }));

    public async Task<Document> SaveSpoken(Project project, string revision, int index, string spoken) =>
        project.Confirm(await Request<Document>(new { op = "spoken", project.Input, project.Output, revision, index, spoken }));

    public async Task Deliver(Project project, Document doc, string destination, bool voice,
        IProgress<EngineEvent>? progress = null, CancellationToken token = default)
    {
        if (!workspace.CanStoreJobs(destination))
            throw new EngineException("conflict", "请在程序和运行库之外选择本地交付位置。");
        var receipt = await Request<Delivery>(new
        {
            op = "deliver", project.Input, project.Output, doc.Edition, doc.Revision, destination, voice
        }, progress, token);
        if (!receipt.Matches(doc, voice))
            throw new EngineException("protocol", "交付回执与请求的版本或文件清单不符。请检查目标目录。");
    }

    public async Task<Document> Run(Project project, IProgress<EngineEvent> progress, CancellationToken token)
    {
        if (!workspace.CanStoreJobs(project.Output))
            throw new EngineException("conflict", "任务目录不可用或位于程序或运行库内。请将完整任务移至独立目录再打开。");
        var opts = project.Options;
        string?[] paths = [project.Input,project.Output,opts.English,opts.Chinese,opts.Reference,opts.Glossary];
        if (paths.Any(path => path != null && !Workspace.IsLocal(path)))
            throw new EngineException("input","任务的素材和参考文件必须在本机磁盘上。");
        var doc = await Request<Document>(new
        {
            op = "run", project.Input, project.Output, project.Options, project.Stop, project.Media.SourceSha256
        }, progress, token);
        if (doc.Stage != (project.Stop ?? "mux") || doc.Options != opts)
            throw new EngineException("conflict", "生成结果与所选阶段或设置不符。请重新载入。");
        return project.Confirm(doc);
    }
}

/// <summary>Attach before sending the request. Windows owns cleanup even if the UI is terminated.</summary>
internal static class ChildProcesses
{
    [StructLayout(LayoutKind.Sequential)]
    private struct Limits
    {
        public long ProcessTime, JobTime;
        public uint Flags;
        public nuint Minimum, Maximum;
        public uint ProcessCount;
        public nuint Affinity;
        public uint Priority, Scheduling;
        public ulong Read, Write, Other, ReadBytes, WriteBytes, OtherBytes;
        public nuint ProcessMemory, JobMemory, PeakProcess, PeakJob;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern SafeFileHandle CreateJobObjectW(nint attributes, nint name);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(SafeFileHandle job, int type, ref Limits limits, int length);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(SafeFileHandle job, SafeProcessHandle process);

    public static SafeFileHandle Attach(Process process)
    {
        var handle = CreateJobObjectW(0, 0);
        var limits = new Limits { Flags = 0x2000 }; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (!handle.IsInvalid && SetInformationJobObject(handle, 9, ref limits, Marshal.SizeOf<Limits>()) &&
            AssignProcessToJobObject(handle, process.SafeHandle)) return handle;
        int error = Marshal.GetLastWin32Error();
        handle.Dispose();
        if (!process.HasExited) process.Kill(true);
        throw new Win32Exception(error, "无法管理引擎子进程，已停止启动任务。");
    }
}
