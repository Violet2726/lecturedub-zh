using Microsoft.Win32.SafeHandles;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Windows.Media.Imaging;

namespace LectureDub;

internal sealed class EngineException(string kind, string message) : Exception(message)
{
    public string Kind { get; } = kind;
}

internal sealed record Health(string Version, string Device, long? FreeMib, string[] Missing,
    string[] Models, string Offline);

internal sealed class Engine(Workspace workspace, string? installation = null)
{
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
            StandardOutputEncoding = Encoding.UTF8,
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
            using var process = Process.Start(StartInfo("lecturedub_zh.studio"))!;
            using var tree = ChildProcesses.Attach(process);
            var diagnostics = Drain(process.StandardError);
            await process.StandardInput.WriteLineAsync(JsonSerializer.Serialize(request, Format.Json));
            // EOF asks the controller to save its last completed step and release the GPU.
            // The job handle covers crashes and a native worker stuck in a device call.
            using var timeout = new CancellationTokenSource();
            using var cancel = cancellation.Register(() =>
            {
                try { process.StandardInput.Close(); } catch (IOException) { }
                timeout.CancelAfter(TimeSpan.FromSeconds(15));
            });
            try
            {
                T? result = default;
                EngineException? failure = null;
                bool received = false;
                while (await process.StandardOutput.ReadLineAsync(timeout.Token) is string line)
                {
                    if (line.Length == 0) continue;
                    var ev = JsonSerializer.Deserialize<EngineEvent>(line, Format.Json)
                        ?? throw new InvalidDataException("引擎返回了空消息。");
                    switch (ev.Event)
                    {
                        case "result":
                            result = ev.Data.Deserialize<T>(Format.Json) ?? throw new InvalidDataException("结果不完整。");
                            received = true;
                            break;
                        case "error":
                            failure = new EngineException(ev.Kind ?? "process", ev.Message ?? "引擎未能完成任务。");
                            break;
                        default:
                            progress?.Report(ev);
                            break;
                    }
                }
                await process.WaitForExitAsync(timeout.Token);
                var tail = await diagnostics.WaitAsync(timeout.Token);
                if (failure?.Kind == "interrupted" || (cancellation.IsCancellationRequested && !received))
                    throw new OperationCanceledException(cancellation);
                if (failure != null) throw failure;
                if (process.ExitCode != 0 || !received)
                    throw new EngineException("process", $"引擎退出，代码 {process.ExitCode}。{tail}");
                return result!;
            }
            catch (OperationCanceledException) when (timeout.IsCancellationRequested)
            {
                throw new OperationCanceledException(cancellation);
            }
        }, cancellation);

    private static async Task<string> Drain(StreamReader reader)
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
            using var tree = ChildProcesses.Attach(process);
            using var cancel = token.Register(tree.Dispose);
            var errors = Drain(process.StandardError);
            using var data = new MemoryStream();
            await process.StandardOutput.BaseStream.CopyToAsync(data, token);
            await process.WaitForExitAsync(token);
            await errors;
            if (process.ExitCode != 0 || data.Length == 0) return null;
            data.Position = 0;
            var image = BitmapFrame.Create(data, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            image.Freeze();
            return image;
        }, token);

    public Task<Document> Open(Project project) =>
        Request<Document>(new { op = "open", project.Output });

    public Task<Document> Save(Project project, string revision, string track, Cue[] cues) =>
        Request<Document>(new { op = "save", project.Output, revision, track, cues });

    public Task<Document> Run(Project project, IProgress<EngineEvent> progress, CancellationToken token)
    {
        var opts = project.Options;
        string?[] paths = [project.Input,project.Output,opts.English,opts.Chinese,opts.Reference,opts.Glossary];
        if (paths.Any(path => path != null && !Workspace.IsLocal(path)))
            throw new EngineException("input","任务的素材和参考文件必须在本机磁盘上。");
        return Request<Document>(new { op = "run", project.Input, project.Output, project.Options, project.Stop }, progress, token);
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
