using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using LibVLCSharp.Shared;
using LectureDub;

static partial class Program
{
    private static void Require(bool value, string description)
    {
        if (!value) throw new InvalidOperationException(description);
        Console.WriteLine("OK   " + description);
    }

    [STAThread]
    public static int Main(string[] args)
    {
        Console.OutputEncoding = new System.Text.UTF8Encoding(false);
        try
        {
            if (args is ["--test-pipe", var mode, var marker]) return PipeFixture(mode, marker);
            using var temp = new TestFolder();
            TestData(new Workspace(temp.Root));
            TestWriteConflicts(new Workspace(Path.Combine(temp.Root, "changes")));
            TestProtocol().GetAwaiter().GetResult();
            TestSource(temp.Root).GetAwaiter().GetResult();
            if (args is ["--check-install", var installed])
            {
                CheckInstalled(installed).GetAwaiter().GetResult();
                return 0;
            }
            if (args is ["--check-player", var playerRoot])
            {
                var folder = Path.GetFullPath(playerRoot);
                Environment.SetEnvironmentVariable("VLC_PLUGIN_PATH", null);
                Core.Initialize(folder);
                using var runtime = new LibVLC("--quiet", "--no-metadata-network-access", "--reset-plugins-cache");
                var index = new FileInfo(Path.Combine(folder, "plugins", "plugins.dat"));
                Require(index.Exists && index.Length > 0, $"indexed packaged LibVLC {runtime.Version}");
                return 0;
            }
            if (args is ["--measure", var install, var root, var request])
                return Measure.Execute(install, root, request).GetAwaiter().GetResult();
            bool bench = args is ["--workbench", _, _, _];
            bool workflow = args is ["--workflow", _, _, _];
            if (bench || workflow) args = args[1..];
            if (args.Length == 0) TestProcessTree(temp.Root).GetAwaiter().GetResult();
            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            app.Resources = new ResourceDictionary
            {
                Source = new Uri("pack://application:,,,/LectureDub;component/Theme.xaml")
            };
            if (args.Length == 0)
            {
                TestAppearance(app);
                return 0;
            }
            if (args.Length != 3) throw new ArgumentException("Specify install folder, real job and output for layout captures.");
            app.Startup += async (_, _) =>
            {
                try
                {
                    var store = new Workspace(Path.Combine(temp.Root, "preview"));
                    if (workflow) await Workflow(store, args[0], args[1], args[2]);
                    else if (bench) await Workbench(store, args[0], args[1], args[2]);
                    else await TestReview(store, args[0], args[1], args[2]);
                    TestAppearance(app);
                    app.Shutdown();
                }
                catch (Exception ex) { Console.Error.WriteLine(ex); app.Shutdown(1); }
            };
            return app.Run();
        }
        catch (Exception ex) { Console.Error.WriteLine(ex); return 1; }
    }

    // Only for a clean Windows build host. Exercise the installed apphost and its
    // real startup and shutdown path, never the workstation of an existing user.
    private static async Task CheckInstalled(string folder)
    {
        string home = Workspace.Home;
        if (Path.Exists(home)) throw new InvalidOperationException("A clean user profile is required.");
        string executable = Path.Combine(Path.GetFullPath(folder), "LectureDub.exe");
        using var process = Process.Start(new ProcessStartInfo(executable) { UseShellExecute = false })!;
        try
        {
            await Wait(() =>
            {
                process.Refresh();
                return process.HasExited || process.MainWindowHandle != 0 &&
                    Directory.Exists(Path.Combine(home, "Library")) &&
                    Directory.Exists(Path.Combine(home, "Runtime", "work", "cache"));
            }, "installed application initialized its own library and engine");
            Require(!process.HasExited && process.MainWindowTitle == "LectureDub ZH" && process.WaitForInputIdle(5000),
                "installed workstation has a responsive primary window");
            Require(process.CloseMainWindow() && process.WaitForExit(15000) && process.ExitCode == 0,
                "normal shutdown of the installed executable");
            Require(Workspace.Read<Preferences>(Path.Combine(home, "preferences.json")) is { Last: null } &&
                !Directory.EnumerateFiles(Path.Combine(home, "Library")).Any(), "first run wrote preferences without a project");
            var health = await new Engine(new Workspace(home), folder).Request<Health>(new { op = "health" });
            Require(health is { Verification: "quick", Missing.Length: > 0 }, "shipped engine responds without model downloads");
        }
        finally
        {
            if (!process.HasExited) process.Kill(true);
        }
    }

    private sealed class TestFolder : IDisposable
    {
        public string Root { get; } = Directory.CreateTempSubdirectory("lecturedub-tests-").FullName;
        public void Dispose() => Directory.Delete(Root, true);
    }

    private static void TestWriteConflicts(Workspace store)
    {
        var failures = new List<string>();
        void Blocked(Action write, string message)
        {
            try { write(); failures.Add(message); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            { Console.WriteLine("OK   " + message); }
        }
        var p = new Project
        {
            Input = Path.Combine(store.Root, "video.mp4"), Output = Path.Combine(store.Root, "job"),
            Media = new(6000, 1280, 720, "h264", null, 0), State = "mux", Error = "prior"
        };
        store.Save(p);
        var queue = new GenerationQueue(store);
        queue.Enqueue(p, "align");
        string catalog = Path.Combine(store.Root, "Library", p.Id + ".json");
        using (File.Open(catalog, FileMode.Open, FileAccess.Read, FileShare.Read))
            Blocked(() => queue.Take(), "failed dequeue does not consume a job");
        if (p.State != "queued" || p.Error != "prior" || queue.Count != 1)
            failures.Add("failed start restored memory");
        else
        {
            queue.Take();
            Require(Workspace.Read<Project>(catalog) is { State: "running", Stop: "align", Error: null },
                "dequeue durable before engine start");
        }
        var issues = new List<string>();
        using (File.Open(catalog, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            var reopened = new Workspace(store.Root).Load(issues);
            Require(reopened.SingleOrDefault()?.State == "interrupted" && issues.Count == 1,
                "locked interrupted catalog stays visible without claiming a durable repair");
        }
        p.State = "mux";
        store.Save(p);
        var draft = new Draft("rev", [new Cue(0, 300, "draft")]);
        var other = new Draft("rev", [new Cue(0, 300, "other")]);
        string file = Path.Combine(store.Drafts, p.Id + ".json");
        foreach (string action in new[] { "write", "clear", "archive" })
        {
            store.GetDraft(p);
            store.StoreDraft(p, draft);
            var date = File.GetLastWriteTimeUtc(file);
            File.WriteAllBytes(file, JsonSerializer.SerializeToUtf8Bytes(other, Format.Json));
            File.SetLastWriteTimeUtc(file, date);
            Blocked(() =>
            {
                if (action == "write") store.StoreDraft(p, draft);
                else if (action == "clear") store.ClearDraft(p);
                else store.ArchiveDraft(p, draft);
            }, "external draft survives " + action);
            if (Workspace.Read<Draft>(file)?.Cues[0].Text != "other") failures.Add("external bytes lost " + action);
        }
        var incomplete = new Draft("rev", [new Cue(0, 200, new string('A', 2048)), new Cue(200, 300, "\ud800")]);
        try { store.CopyDraft(p, incomplete); failures.Add("incomplete UTF-16 exported"); }
        catch (System.Text.EncoderFallbackException)
        {
            Require(!Directory.EnumerateFiles(store.Drafts, "*.srt").Any() &&
                !Directory.EnumerateFiles(store.Drafts, "*.tmp").Any() && Workspace.Read<Draft>(file)?.Cues[0].Text == "other",
                "an aborted archive leaves the real draft and no partial SRT");
        }
        var concurrent = new Workspace(store.Root);
        var current = concurrent.Load([]).Single();
        current.Position = 730;
        concurrent.Save(current);
        Blocked(() => store.Save(p), "catalog content checked on write");
        Blocked(() => store.Forget(p), "catalog content checked on removal");
        if (Workspace.Read<Project>(catalog)?.Position != 730) failures.Add("newer catalog lost");
        store.Settings = new Preferences(Volume: 12);
        concurrent.Settings = concurrent.Settings with { Volume = 55 };
        Blocked(() => store.Settings = new Preferences(Volume: 19), "external preferences preserved");
        if (concurrent.Settings.Volume != 55) failures.Add("external settings lost");
        Require(failures.Count == 0, "external changes and queue transitions: " + string.Join(", ", failures));
    }

    private static void TestData(Workspace workspace)
    {
        int[] times = [0, 1, 999, 59999, 60000, 3599999, 3600000, 360834517];
        Require(times.All(t => Format.TryTime(Format.Clock(t, true), out var got) && got == t), "millisecond round trips over an hour");
        Require(new[] { "99:99", "-2:03", "00:08.0021", "12::3", "00:00." }.All(t => !Format.TryTime(t, out _)), "invalid time excluded");
        var line = new Line(1, 100, 1300, "A", "例子", "例子。", [0], ["核对"], [], new Listen("例子", false, false),
            1.0, 1250, 1000, 1000, 0, "a", false);
        ReviewRow[] rows = [new(line, true), new(line with { Index = 2, Start = 1500, End = 3400, Identity = "b" }, false)];
        Require(ReviewRow.At(rows, 99) == -1 && ReviewRow.At(rows, 100) == 0 && ReviewRow.At(rows, 1300) == -1 &&
            ReviewRow.At(rows, 1500) == 1, "half-open timeline and silent gaps");
        rows[0].Change(new Cue(100, 1600, "校订"));
        Require(ReviewRow.Invalid(rows, 3400) == 0 && rows[0].Dirty && !rows[0].Reviewed, "overlap and invalidated approval");
        Require(rows[1].Matches("review", "#2") && !rows[1].Matches("review", "#1"), "search and filter");
        Require(rows[0].Matches("all", "校订") && !rows[0].Matches("all", "例子") &&
            !rows[0].Matches("all", "核对") && rows[1].Matches("all", "核对"),
            "draft search only offers evidence still visible in the editor");
        Require(!rows[0].NeedsReview && !rows[0].Matches("review", "") &&
            rows[0].Matches("edited", "") && !rows[0].Hint.Contains("例子"),
            "draft cannot count a warning about superseded audio or text");
        var silent = new ReviewRow(line with { Notes = [], Qc = new Listen(null, false, false) }, false);
        var heard = new ReviewRow(line with { Notes = [] }, false);
        Require(silent.Hint != heard.Hint && silent.Description != heard.Description &&
            !heard.Reviewed && !silent.Reviewed, "unassessed and machine-checked cues are distinct from approval");
        var textOnly = new ReviewRow(line with { Notes = [], RawMs = null, FittedMs = null, Speed = null,
            SpeechEnd = null, Take = null, Qc = new Listen(null, false, false) }, false);
        Require(textOnly.Assessment.Contains("机检") && textOnly.Assessment.Contains("未配音") &&
            !textOnly.Assessment.Contains("已核对"), "a text-only check is distinct from listening and human approval");
        var history = new EditHistory();
        var a = new Cue(0, 500, "一");
        var b = a with { Text = "一二" };
        var c = b with { Text = "一二三" };
        history.Add(0, a, b, 100);
        history.Add(0, b, c, 200);
        history.Add(1, b, c);
        Require(history.Step(false) == (1, b) && history.Step(false) == (0, a) && !history.CanUndo,
            "undo crosses sentences and groups adjacent typing");
        Require(history.Step(true) == (0, c), "redo restores the whole edit");
        history.Add(1, b, a);
        Require(!history.CanRedo, "a new change discards only the redo branch");
        var clean = new ReviewRow(line, true);
        Require(clean.Description.Contains("已核对") && clean.Hint.Contains("已核对") &&
            clean.Hint.Contains(clean.TimeRange) && clean.Hint.EndsWith("核对"), "approval, time and notes remain accessible");
        ReviewRow[] span = [clean, rows[1]];
        Require(Timeline.ClampBoundary(span, 0, 3400, false, 1700) == 1500 &&
            Timeline.ClampBoundary(span, 1, 3400, true, 200) == 1300 &&
            Timeline.ClampBoundary(span, 1, 3400, false, 1200) == 1501 &&
            Timeline.ClampBoundary(span, 0, 3400, true, -300) == 0, "cue handles respect neighbors and the media clock");
        var p = new Project
        {
            Input = Path.Combine(workspace.Root, "课 & 1.mp4"),
            Output = Path.Combine(workspace.Root, "job"),
            Media = new(6000, 1280, 720, "h264", null, 0),
            State = "running"
        };
        var alternate = p.Media with { AudioStreams = 2, AudioOrdinal = 1, AudioLanguage = "eng" };
        Require(alternate.Valid && alternate.AudioSummary == "音轨 2/2 · 英语" &&
            !(alternate with { AudioOrdinal = 2 }).Valid && !(alternate with { AudioOrdinal = -1 }).Valid &&
            !(alternate with { AudioLanguage = "EN" }).Valid, "selected audio is in range and labeled");
        var channel = new EngineReply<MediaInfo>();
        string tracks = $$$"""
            {"protocol":"{{{Engine.Protocol}}}","event":"result","data":{"duration":6000,"width":640,"height":360,"codec":"av1",
             "source_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
             "audio_streams":2,"audio_ordinal":0,"audio_language":"eng",
             "audio_tracks":[{"language":"eng","title":"A","default":true,"recommended":true},
                             {"language":"und","title":"B","default":false,"recommended":false}]}}
            """;
        channel.Accept(tracks);
        var specified = channel.Finish(0, "", default).SelectAudio(2);
        Require(specified.AudioOrdinal == 1 && specified.AudioSummary.Contains("语言未标注") &&
            specified.AudioTracks![0].Recommended && specified.AudioTracks[1].Title == "B" &&
            !(specified with { AudioStreams = 3 }).Valid && !(specified with { AudioLanguage = "eng" }).Valid,
            "manual track is 1-based, preserves recommendation and cannot borrow language metadata");
        try { specified.SelectAudio(0); throw new InvalidOperationException("invalid audio choice"); }
        catch (EngineException ex) { Require(ex.Kind == "media", "manual audio must exist"); }
        workspace.Save(p);
        workspace.ClearDraft(p);
        Require(!p.HasDraft && workspace.GetDraft(p) == null, "fresh workspace can close without a draft folder");
        workspace.StoreDraft(p, new Draft("revision", rows.Select(r => r.Value).ToArray()));
        var recovered = workspace.Load([]).Single();
        Require(recovered.State == "interrupted" && workspace.GetDraft(recovered)?.Cues[0].Text == "校订", "crash recovery and draft persistence");
        var broken = Path.Combine(workspace.Root, "Drafts", p.Id + ".json");
        File.WriteAllText(broken, "{\"cues\":null}");
        try { workspace.GetDraft(recovered); throw new InvalidOperationException("invalid draft accepted"); }
        catch (InvalidDataException) { Require(File.ReadAllText(broken) == "{\"cues\":null}", "damaged draft preserved"); }
        workspace.StoreDraft(recovered, new Draft("fixed", [new Cue(0, 250, "")]));
        try { workspace.PreserveInvalidDraft(recovered); throw new InvalidOperationException("repaired draft renamed"); }
        catch (IOException) { Require(workspace.GetDraft(recovered)?.Revision == "fixed", "repaired draft remains active"); }
        File.WriteAllText(broken, "{\"revision\":\"broken\",\"cues\":[{\"start\":40,\"end\":20,\"text\":\"t\"}]}");
        try { workspace.GetDraft(recovered); throw new InvalidOperationException("inverted timing accepted"); }
        catch (InvalidDataException) { Require(File.Exists(broken), "malformed timeline does not reach the player"); }
        var queue = new GenerationQueue(workspace);
        Require(!queue.Enqueue(recovered, "align"), "never queue a project with an unread draft");
        workspace.ClearDraft(recovered);
        recovered.State = "mux";
        recovered.Stop = null;
        Require(queue.Enqueue(recovered, "translate") && !queue.Enqueue(recovered, null) && queue.Count == 1,
            "queue acquires a project once");
        string record = Path.Combine(workspace.Root, "Library", p.Id + ".json");
        using (File.Open(record, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            try { queue.Withdraw(recovered); throw new InvalidOperationException("locked catalog overwritten"); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                Require(recovered.State == "queued" && recovered.Stop == "translate" && queue.Count == 1,
                    "failed withdrawal preserves queue and requested goal");
            }
        }
        Require(queue.Withdraw(recovered) && recovered.State == "mux" && recovered.Stop == null && queue.Count == 0,
            "withdrawal restores the previous edition");
        using (File.Open(record, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            try { queue.Enqueue(recovered, "align"); throw new InvalidOperationException("locked enqueue"); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                Require(recovered.State == "mux" && recovered.Stop == null && queue.Count == 0,
                    "failed enqueue preserves previous edition");
            }
        }
        var entry = new Project { Input = p.Input, Output = p.Output, Media = p.Media with { Codec = null! } };
        workspace.Save(entry);
        var errors = new List<string>();
        Require(workspace.Load(errors).Single().Id == p.Id && errors.Count == 1 &&
            File.Exists(Path.Combine(workspace.Root, "Library", entry.Id + ".json")), "bad metadata isolated without deleting a job");
        Require(!Workspace.IsLocal(@"\\host\videos\a.mp4") && !Workspace.IsLocal("https://example.invalid"), "local media only");
        Require(!Workspace.IsLocal(Path.Combine(workspace.Root, "video.mp4:copy")) &&
            !Workspace.IsLocal("C:relative") && !Workspace.IsLocal("D:\\bad\0"),
            "ambiguous and alternate stream names stay outside the engine");
        Require(!workspace.CanStoreJobs(Path.Combine(AppContext.BaseDirectory, "jobs")),
            "jobs stay outside the installation");
        Require(workspace.CanStoreJobs(workspace.DefaultStorage) && !workspace.CanStoreJobs(workspace.Runtime) &&
            !workspace.CanStoreJobs(Path.Combine(workspace.RuntimeLocation, "jobs")), "jobs stay outside runtime storage");
    }

    private static async Task TestSource(string directory)
    {
        string file = Path.Combine(directory, "original.dat");
        File.WriteAllBytes(file, [7, 8, 9]);
        string fingerprint = Convert.ToHexStringLower(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(file)));
        var project = new Project
        {
            Input = file, Output = directory, Revision = "saved", State = "interrupted",
            Media = new(6000, 1280, 720, "h264", null, 0, SourceSha256: fingerprint)
        };
        using (await project.HoldSource(false))
        {
            using var shared = File.OpenRead(file);
            Require(shared.Length == 3, "source guard permits decoders");
            shared.Dispose();
            try { File.WriteAllBytes(file, [1, 2, 3]); throw new InvalidOperationException("held source was replaced"); }
            catch (IOException) { Require(File.ReadAllBytes(file)[0] == 7, "active source cannot change during audition"); }
        }
        var stamp = File.GetLastWriteTimeUtc(file);
        File.WriteAllBytes(file, [1, 2, 3]);
        File.SetLastWriteTimeUtc(file, stamp);
        try { using var invalid = await project.HoldSource(false); throw new InvalidOperationException("replaced source"); }
        catch (EngineException ex) { Require(ex.Kind == "source", "same-size and same-date source replacement rejected"); }
        File.Delete(file);
        var doc = new Document("saved", "mux", project.Media, "", [], [], null, [], 1, 1, new(), "edition");
        Require(project.HasAudio(doc) && !project.HasAudio(doc with { Revision = "old" }) &&
            !project.HasAudio(doc with { Options = new Options(KeepOriginal: true) }),
            "attempt status is independent of a verified edition, revision and settings");
        project.Media = project.Media with { SourceSha256 = null };
        project.Confirm(doc);
        Require(project.Media.SourceSha256 == fingerprint, "a verified open binds an existing catalog record");
        try
        {
            project.Confirm(doc with { Media = doc.Media with { SourceSha256 = new string('0', 64) } });
            throw new InvalidOperationException("cross-source reply accepted");
        }
        catch (EngineException ex) { Require(ex.Kind == "source", "cross-source document rejected"); }
        try
        {
            project.Confirm(doc with { Media = doc.Media with { Duration = 6001, Width = 1278 } });
            throw new InvalidOperationException("different media clocks accepted");
        }
        catch (EngineException ex)
        {
            Require(ex.Kind == "cache" && project.Media == doc.Media &&
                ex.Message.Contains("00:06.000") && ex.Message.Contains("00:06.001") &&
                ex.Message.Contains("1280") && ex.Message.Contains("1278"),
                "a media conflict identifies both measured clocks and frame sizes");
        }

        var files = new Dictionary<string, string> { ["dubbed.mp4"] = fingerprint,
            ["en.srt"] = fingerprint, ["zh.srt"] = fingerprint };
        var receipt = new Delivery("1", doc.Edition, doc.Revision, true, files);
        Require(receipt.Matches(doc, false) && !receipt.Matches(doc, true) &&
            !receipt.Matches(doc with { Edition = "other" }, false) &&
            !receipt.Matches(doc with { Revision = "other" }, false), "delivery binds the requested files and edition");
        files["mandarin.wav"] = fingerprint;
        Require(receipt.Matches(doc, true), "complete delivery with the requested voice");
        files["zh.srt"] = "bad";
        Require(!receipt.Matches(doc, true), "invalid export checksum never confirms delivery");
        project.State = "running";
        Require(!project.HasAudio(doc), "generation closes old audio before a switch");
    }

    private static ProcessStartInfo PipeChild(string mode, string marker)
    {
        var start = new ProcessStartInfo(Environment.ProcessPath!)
        {
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
        };
        if (Path.GetFileNameWithoutExtension(start.FileName).Equals("dotnet", StringComparison.OrdinalIgnoreCase))
            start.ArgumentList.Add(typeof(Program).Assembly.Location);
        foreach (string arg in new[] { "--test-pipe", mode, marker }) start.ArgumentList.Add(arg);
        return start;
    }

    private static int PipeFixture(string mode, string marker)
    {
        if (mode == "descendant") { Thread.Sleep(12000); return 0; }
        if (Console.ReadLine() == null) return 1;
        if (mode == "echo")
        {
            Console.WriteLine(JsonSerializer.Serialize(new { protocol = Engine.Protocol, @event = "result", data = new { ok = true } }));
            return 0;
        }
        if (mode == "progress")
        {
            Console.Error.Write(new string('x', 512 * 1024));
            for (int i = 0; i < 9; i++)
            {
                Console.WriteLine($$$"""{"protocol":"{{{Engine.Protocol}}}","event":"activity"}""");
                Thread.Sleep(300);
            }
            Console.WriteLine($$$"""{"protocol":"{{{Engine.Protocol}}}","event":"result","data":{"ok":true}}""");
            return 0;
        }
        using var child = Process.Start(PipeChild("descendant", marker))!;
        File.WriteAllText(marker, child.Id.ToString());
        Thread.Sleep(12000); // Deliberately ignore EOF and cancellation.
        return 0;
    }

    private static async Task TestProcessTree(string root)
    {
        string marker = Path.Combine(root, "descendant.pid");
        Task<JsonElement> Send(string mode, CancellationToken cancellation = default) =>
            Engine.Exchange<JsonElement>(PipeChild(mode, marker), "request", null, cancellation,
                TimeSpan.FromSeconds(2), TimeSpan.FromMilliseconds(300));
        Require((await Send("progress")).GetProperty("ok").GetBoolean(), "active long request and diagnostic backpressure");

        // A caller that accesses StandardOutput owns the stream even after
        // Process.Dispose. Repeated requests should not depend on a finalizer.
        using var host = Process.GetCurrentProcess();
        for (int i = 0; i < 3; i++) await Send("echo");
        host.Refresh();
        int before = host.HandleCount;
        const int repeats = 16;
        for (int i = 0; i < repeats; i++) await Send("echo");
        host.Refresh();
        Console.WriteLine($"pipe handles {before} -> {host.HandleCount} over {repeats} calls");
        Require(host.HandleCount - before < repeats, "process pipes released on return");
        foreach (bool cancel in new[] { false, true })
        {
            File.Delete(marker);
            using var stop = new CancellationTokenSource();
            var elapsed = Stopwatch.StartNew();
            var request = Send("silent", stop.Token);
            await Wait(() => File.Exists(marker), "child owns descendant", 4);
            if (cancel) stop.Cancel();
            try { await request; throw new InvalidOperationException("silent controller succeeded"); }
            catch (OperationCanceledException) when (cancel) { }
            catch (EngineException ex) when (!cancel && ex.Kind == "timeout") { }
            Require(elapsed.Elapsed.TotalSeconds < (cancel ? 2 : 7), $"bounded termination cancel={cancel}");
            int pid = int.Parse(File.ReadAllText(marker));
            try
            {
                using var descendant = Process.GetProcessById(pid);
                Require(descendant.WaitForExit(3000), "no surviving descendant");
            }
            catch (ArgumentException) { Require(true, "descendant already reaped"); }
        }
    }

    private static async Task TestStill()
    {
        using var output = new MemoryStream();
        var encoder = new BmpBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(BitmapSource.Create(131, 74, 96, 96,
            PixelFormats.Bgr24, null, new byte[396 * 74], 396)));
        encoder.Save(output);
        var original = output.ToArray();
        output.Position = 0;
        var loaded = await Engine.ReadStill(output, 131, 74, default);
        Require(loaded.SequenceEqual(original), "one full preview frame including row padding");
        foreach (var invalid in new byte[][] { original[..4], original[..^1], [..original, 0],
            [0, ..original[1..]], [66, 77, 255, 255, 255, 127], [66, 77, 0, 0, 0, 0] })
        {
            using var data = new MemoryStream(invalid);
            try
            {
                await Engine.ReadStill(data, 131, 74, default);
                throw new InvalidOperationException("Accepted damaged preview data");
            }
            catch (IOException) { }
        }
        Console.WriteLine("OK   truncated, oversized and trailing preview bytes rejected");
    }

    private static async Task TestProtocol()
    {
        await TestStill();
        string result = $$$"""{"protocol":"{{{Engine.Protocol}}}","event":"result","data":{"files":["dubbed.mp4"]}}""";
        static void Invalid(Action action)
        {
            try { action(); }
            catch (EngineException ex) when (ex.Kind is "protocol" or "process") { return; }
            throw new InvalidOperationException("Accepted an inconsistent reply");
        }
        var reply = new EngineReply<JsonElement>();
        reply.Accept($$$"""{"protocol":"{{{Engine.Protocol}}}","event":"activity"}""");
        reply.Accept(result);
        Require(reply.Finish(0, "", default).GetProperty("files")[0].GetString() == "dubbed.mp4",
            "typed versioned terminal response");
        Invalid(() => reply.Accept(result));
        Invalid(() => reply.Finish(3, "failed", default));
        Invalid(() => new EngineReply<Health>().Accept(result));
        Invalid(() => new EngineReply<Health>().Accept(
            $$$"""{"protocol":"{{{Engine.Protocol}}}","event":"result","data":{"version":"0.0.0","device":"GPU","models":[],"missing":[],"offline":"local","verification":"quick"}}"""));
        var probe = new { protocol = Engine.Protocol, @event = "result", data = new {
            version = typeof(Engine).Assembly.GetName().Version!.ToString(3), device = "GPU",
            models = Array.Empty<string>(), missing = Array.Empty<string>(), offline = "local", verification = "quick" } };
        new EngineReply<Health>().Accept(JsonSerializer.Serialize(probe));
        Invalid(() => new EngineReply<Health>().Accept(JsonSerializer.Serialize(probe with {
            data = probe.data with { verification = "invented" } })));
        Invalid(() => new EngineReply<Health>().Accept(JsonSerializer.Serialize(probe with {
            data = probe.data with { missing = new string[] { null! } } })));
        Invalid(() => new EngineReply<Document>().Accept(result));
        Invalid(() => new EngineReply<MediaInfo>().Accept(result));
        Invalid(() => new EngineReply<MediaInfo>().Accept(
            $$$"""{"protocol":"{{{Engine.Protocol}}}","event":"result","data":{"duration":200,"width":640,"height":360,"codec":"h264"}}"""));
        Invalid(() => new EngineReply<JsonElement>().Finish(0, "", default));
        Invalid(() => new EngineReply<JsonElement>().Accept("""{"protocol":"0.0.0","event":"started"}"""));
        Invalid(() => new EngineReply<JsonElement>().Accept("""{"protocol":1,"event":"started"}"""));
        Invalid(() => new EngineReply<JsonElement>().Accept($$$"""{"protocol":"{{{Engine.Protocol}}}","event":"progress","current":11,"total":10}"""));
        var lines = new List<string>();
        var large = new string('圆', 32769);
        using var input = new StringReader($"{large}\n{result}\n");
        await foreach (var line in Engine.Messages(input, default)) lines.Add(line);
        Require(lines.SequenceEqual([large, result]), "framing survives multiple reads and coalesced messages");
        try
        {
            using var truncated = new StringReader(result);
            await foreach (var _ in Engine.Messages(truncated, default)) { }
            throw new InvalidOperationException("Accepted message without newline");
        }
        catch (EngineException ex) { Require(ex.Kind == "protocol", "truncated reply rejected"); }
    }

    private static async Task Wait(Func<bool> when, string description, int timeoutSeconds = 30)
    {
        var elapsed = Stopwatch.StartNew();
        while (!when() && elapsed.Elapsed.TotalSeconds < timeoutSeconds) await Task.Delay(50);
        Require(when(), description);
    }

    private static LibVLCSharp.Shared.MediaPlayer? CurrentPlayer(MainWindow win) =>
        win.Video.Children.OfType<LibVLCSharp.WPF.VideoView>()
            .SingleOrDefault(view => view.Visibility == Visibility.Visible)?.MediaPlayer;

    private static async Task Capture(FrameworkElement page, string output, string name, MainWindow? player = null)
    {
        // Rendering a child alone bypasses text rendering settings on its
        // visual ancestors. Full-window captures must start at the Window.
        page.UpdateLayout();
        var dpi = VisualTreeHelper.GetDpi(page);
        var frame = new RenderTargetBitmap((int)Math.Ceiling(page.ActualWidth * dpi.DpiScaleX),
            (int)Math.Ceiling(page.ActualHeight * dpi.DpiScaleY), dpi.PixelsPerInchX, dpi.PixelsPerInchY, PixelFormats.Pbgra32);
        if (player == null) frame.Render(page);
        if (player != null)
        {
            // RenderTargetBitmap omits child HWNDs. Ask VLC for a decoded frame
            // at the cursor and fit it inside the measured viewport.
            using var temp = new TestFolder();
            string file = Path.Combine(temp.Root, name + "-video.png");
            var media = CurrentPlayer(player)!;
            var saved = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            void OnSnapshot(object? sender, MediaPlayerSnapshotTakenEventArgs args) => saved.TrySetResult();
            media.SnapshotTaken += OnSnapshot;
            try
            {
                Require(media.TakeSnapshot(0, file, 960, 0), "native picture requested");
                await saved.Task.WaitAsync(TimeSpan.FromSeconds(10));
                // On hardware surfaces the snapshot is produced by the next presentation.
                // Pause only once this picture is available.
                player.PlayButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                await Wait(() => media.State == VLCState.Paused, name + " paused");
            }
            finally { media.SnapshotTaken -= OnSnapshot; }
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ContextIdle);
            frame.Render(page);
            using var input = File.OpenRead(file);
            var image = BitmapFrame.Create(input, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            var view = player.Screen;
            var location = view.TranslatePoint(new Point(), page);
            double factor = Math.Min(view.ActualWidth / image.PixelWidth, view.ActualHeight / image.PixelHeight);
            double w = image.PixelWidth * factor, h = image.PixelHeight * factor;
            var visual = new DrawingVisual();
            using (var dc = visual.RenderOpen())
                dc.DrawImage(image, new Rect(location.X + (view.ActualWidth - w) / 2,
                    location.Y + (view.ActualHeight - h) / 2, w, h));
            frame.Render(visual);
        }
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(frame));
        Directory.CreateDirectory(output);
        using var stream = File.Create(Path.Combine(output, name + ".png"));
        encoder.Save(stream);
    }

    private static async Task CheckPlaybackSwitches(MainWindow win, Project project, Document doc)
    {
        // Compare equivalent paused states after decoder, still and thread-pool warm-up.
        const int warmup = 4, switches = 32;
        var mixed = Path.Combine(project.Output, doc.Stage == "mux" ? "dubbed.mp4" : @".cache\preview.mkv");
        using var process = Process.GetCurrentProcess();
        var samples = new List<int>();
        double anchor = win.SeekBar.Value;
        var elapsed = Stopwatch.StartNew();
        for (int i = 0; i < warmup + switches; i++)
        {
            bool chinese = i % 2 == 0;
            (chinese ? win.Dubbed : win.Original).IsChecked = true;
            var player = CurrentPlayer(win)!;
            await Wait(() => !win.PreviewLoading.IsVisible && win.PreviewPoster.Source != null &&
                player.State == VLCState.Paused && player.VoutCount > 0, "paused frame after track switch");
            using var active = player.Media!;
            var expected = chinese ? mixed : project.Input;
            if (!string.Equals(new Uri(active.Mrl).LocalPath, expected, StringComparison.OrdinalIgnoreCase) ||
                Math.Abs(player.Time + (chinese ? 0 : doc.Media.VideoShiftUs / 1000) - win.SeekBar.Value) > 250 ||
                player.AudioTrack != player.AudioTrackDescription.Where(t => t.Id >= 0)
                    .ElementAt(chinese ? 0 : doc.Media.AudioOrdinal).Id)
                throw new InvalidOperationException($"Wrong media, clock or audio after switch {i + 1}.");
            Click(win.PlayButton);
            await Wait(() => player.State == VLCState.Playing && win.SeekBar.Value >= anchor + 450 &&
                active.Statistics.DisplayedPictures > 0, "active picture and clock advance after switch");
            Click(win.PlayButton);
            win.SeekBar.Value = anchor;
            if (!chinese && i + 1 >= warmup)
            {
                process.Refresh();
                samples.Add(process.HandleCount);
            }
        }
        using var released = File.Open(mixed, FileMode.Open, FileAccess.Read, FileShare.None);
        Require(win.Video.Children.Count <= 2, "at most one display surface per preview source");
        Console.WriteLine($"switches_ms {elapsed.ElapsedMilliseconds} handles {string.Join(',', samples)}");
        // Even one retained handle per switch would grow without bound in a long session.
        int growth = samples.TakeLast(3).Order().ElementAt(1) - samples.Take(3).Order().ElementAt(1);
        Require(growth < switches, "repeated playback switches release outputs and file handles");
    }

    private static async Task CheckProjectSwitches(Project project, Document doc)
    {
        // Unlike the A/B buttons, opening a project detaches the current input
        // before the next file has even been validated.
        var host = new Grid();
        var window = new Window { Content = host, ShowActivated = false, Width = 640, Height = 420 };
        window.Show();
        try
        {
            using var process = Process.GetCurrentProcess();
            using var playback = new Playback(host, 0);
            var samples = new List<int>();
            const int repeats = 24;
            var file = Path.Combine(project.Output, doc.Stage == "mux" ? "dubbed.mp4" : @".cache\preview.mkv");
            for (int i = 0; i < repeats + 4; i++)
            {
                playback.Show(file, 0, doc.Media.Duration, 0);
                playback.Play();
                await Wait(() => playback.Position >= 180, "new project plays");
                playback.Close();
                using var released = File.Open(file, FileMode.Open, FileAccess.Read, FileShare.None);
                if (i < 4) continue;
                process.Refresh();
                samples.Add(process.HandleCount);
            }
            Console.WriteLine($"project_switch_handles {string.Join(',', samples)}");
            int growth = samples.TakeLast(3).Order().ElementAt(1) - samples.Take(3).Order().ElementAt(1);
            Require(growth < repeats, "closing each project releases inputs without leaking native outputs");
        }
        finally { window.Close(); }
    }

    private static Engine InstalledEngine(string install) =>
        new(new Workspace(Environment.GetEnvironmentVariable("LECTUREDUB_TEST_HOME") ?? Workspace.Home),
            Path.GetFullPath(install));

    private static async Task TestReview(Workspace store, string install, string job, string output)
    {
        using var header = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(job, "job.json")));
        var source = header.RootElement.GetProperty("input").GetString()!;
        var engine = InstalledEngine(install);
        var media = await engine.Request<MediaInfo>(new { op = "probe", input = source });
        store.Settings = new Preferences(Volume: 0);
        var project = new Project { Input = source, Output = Path.GetFullPath(job), Media = media, State = "mux" };
        var doc = await engine.Open(project);
        Require(doc.Stage is "mux" or "align" && doc.Lines.Length > 1 && doc.Waveform is { Length: > 0 }, "verified document over UTF-8 process pipes");
        project.Options = doc.Options;
        project.State = doc.Stage;
        // The engine package can report missing dependencies without any model or private Python packages.
        var empty = new Engine(store, Path.GetFullPath(install));
        var first = new MainWindow(store, empty) { ShowActivated = false, Width = 840, Height = 500 };
        first.Show();
        await Wait(() => first.WelcomeButton.IsEnabled, "first run without runtime");
        Require(!first.ImportButton.IsEnabled && first.WelcomeAction.Text == "准备引擎",
            "first use points to offline installation");
        await Capture(first, output, "first-run");
        _ = first.Dispatcher.InvokeAsync(() => Click(first.WelcomeButton));
        var setup = await Panel("本地引擎与存储");
        await Capture(setup, output, "prepare");
        var missingList = Field(setup, "缺少的引擎资源");
        Click(Controls<Button>(setup).Single(b => b.Content?.ToString() == "查看缺失项"));
        await Wait(() => missingList.IsVisible && missingList.Text.Length > 0, "missing resources accessible without hover");
        await Capture(setup, output, "missing");
        setup.Close();
        await Wait(() => first.WelcomeButton.IsEnabled, "closed first-run environment");
        first.Close();

        var win = new MainWindow(store, engine) { ShowActivated = false, Width = 1460, Height = 935 };
        win.Show();
        await Wait(() => win.WelcomeButton.IsEnabled, "initial environment check returned");
        await Capture(win, output, "welcome");
        Click(win.AppearanceButton);
        await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ContextIdle);
        await Capture(win, output, "welcome-light");
        var import = new ProjectDialog([source], media) { Owner = win, ShowActivated = false };
        import.Show();
        await Capture(import, output, "import");
        import.Close();
        var health = await engine.Request<Health>(new { op = "health" });
        var environment = new EnvironmentDialog(engine, store, health, store.DefaultStorage, true) { Owner = win, ShowActivated = false };
        environment.Show();
        await Capture(environment, output, "environment");
        var verify = Controls<Button>(environment).Single(b => b.Content?.ToString() == "完整校验");
        var progress = Controls<ProgressBar>(environment).Single();
        Click(verify);
        await Wait(() => progress.IsVisible && !progress.IsIndeterminate, "model verification reports progress");
        await Capture(environment, output, "checking");
        Click(Controls<Button>(environment).Single(b => b.Content?.ToString() == "取消校验"));
        await Wait(() => verify.IsEnabled, "verification cancellation released controls");
        Require(environment.Verified == null, "cancelled verification does not claim integrity");
        var timer = Stopwatch.StartNew();
        Click(verify);
        await Wait(() => verify.IsEnabled, "full model and runtime verification returned", 240);
        Require(health.Verification == "quick" && environment.Verified is { Missing.Length: 0, Verification: "files" or "tree" },
            "quick discovery and completed resource verification are distinct");
        Console.WriteLine($"verified_resources_ms  {timer.ElapsedMilliseconds}");
        environment.Close();
        win.Close();
        store.Save(project);
        win = new MainWindow(store, engine) { ShowActivated = false, Width = 1460, Height = 935 };
        win.Show();
        await Wait(() => win.Lines.Items.Count == doc.Lines.Length && win.Projects.IsEnabled, "full document loaded");
        Require(Palette.IsLight, "appearance survives a workspace restart");
        int index = Math.Min(8, doc.Lines.Length - 1);
        win.Lines.SelectedIndex = index;
        var player = CurrentPlayer(win) ?? throw new InvalidOperationException("Playback not initialized.");
        var cue = doc.Lines[index];
        string? lastState = null;
        await Wait(() =>
        {
            string state = $"{player.State}   vout={player.VoutCount}   {player.Time}   {win.Warning.Text}   {win.PlayerInfo.Text}";
            if (state != lastState) Console.WriteLine(lastState = state);
            if (win.PlayerInfo.Text.Length != 0) throw new InvalidOperationException(win.PlayerInfo.Text);
            return player.State == VLCState.Paused && player.VoutCount > 0;
        }, "native video paused");
        await Task.Delay(550);
        Console.WriteLine($"Position {player.Time} ms at cue {cue.Start} ms, audio {player.AudioTrack}, viewport {win.Screen.ActualWidth:0} × {win.Screen.ActualHeight:0}.");
        Require(Math.Abs(player.Time - cue.Start) < 160, "paused seek to matching sentence");
        var tracks = player.AudioTrackDescription.Where(t => t.Id >= 0).ToArray();
        if (doc.Stage == "align")
            Require(tracks.Length == 1 && player.AudioTrack == tracks[0].Id, "preview uses the single fitted Mandarin track");
        else
            Require(tracks.Length > 0 && player.AudioTrack == tracks[0].Id, "delivery preview uses the Mandarin audio track");
        Require(win.Chinese.Text == doc.Lines[win.Lines.SelectedIndex].Chinese && win.Dubbed.IsEnabled &&
            win.ExportButton.IsEnabled == (doc.Stage == "mux"),
            "selection and delivery follow the verified report");
        win.PlayButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait(() => player.State == VLCState.Playing && player.Time > cue.Start + 260, "preview clock advances");
        await Capture(win, output, "review", win);
        Click(win.AppearanceButton);
        await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ContextIdle);
        Click(win.PlayButton);
        await Wait(() => player.State == VLCState.Playing && player.Time > cue.Start + 350, "preview after appearance change");
        await Capture(win, output, "night", win);
        var container = win.Lines.ItemContainerGenerator.ContainerFromIndex(index) as ListBoxItem;
        Require(container != null && container.IsSelected &&
            container.TranslatePoint(new Point(), win.Lines).Y is double top && top > -2 && top < win.Lines.ActualHeight,
            "selected line visible in virtualized list");
        long position = player.Time;
        Console.WriteLine($"Switching from {position} ms, cursor {win.PlayTime.Text}");
        win.Original.IsChecked = true;
        player = CurrentPlayer(win)!;
        lastState = null;
        await Wait(() =>
        {
            string state = $"{player.State}   vout={player.VoutCount}   {player.Time}   {win.Warning.Text}   {win.PlayerInfo.Text}";
            if (state != lastState) Console.WriteLine(lastState = state);
            if (win.PlayerInfo.Text.Length != 0) throw new InvalidOperationException(win.PlayerInfo.Text);
            return player.State == VLCState.Paused && Math.Abs(player.Time - position) < 550 && player.VoutCount > 0;
        }, "original and Mandarin preview share a timebase");
        await CheckPlaybackSwitches(win, project, doc);
        double small = win.Screen.ActualWidth;
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        win.UpdateLayout();
        Require(win.Screen.ActualWidth > small * 1.5 && CurrentPlayer(win) == player &&
            win.LiveChinese.Text == cue.Chinese && win.LiveEnglish.Text == cue.English,
            "expanded original keeps the decoder and shows both working captions");
        win.PlayButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait(() => player.State == VLCState.Playing && player.Time > position + 250, "expanded playback");
        await Capture(win, output, "focus", win);
        win.ExpandButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        win.UpdateLayout();
        Require(Math.Abs(win.Screen.ActualWidth - small) < 1, "preview splitter restored");
        win.SeekBar.Value = Math.Max(0, doc.Media.Duration - 720);
        Click(win.PlayButton);
        await Wait(() => player.State == VLCState.Ended && win.SeekBar.Value == doc.Media.Duration, "reached EOF");
        win.SeekBar.Value = cue.Start;
        await Wait(() => player.State == VLCState.Paused && player.VoutCount > 0 && Math.Abs(player.Time - cue.Start) < 250,
            "seeking from EOF restores a paused video output without Play");
        var beforeSearch = win.PlayTime.Text;
        win.Find.Text = "#2";
        Require(win.Lines.Items.Count == doc.Lines.Length && win.PlayTime.Text == beforeSearch && win.FindCount.Text == "1 处",
            "typing a query keeps context");
        win.NextHit.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Require(win.EnglishText.Text == doc.Lines[1].English && win.Lines.SelectedIndex == 1, "jump by original index");
        win.Find.Clear();
        win.Lines.SelectedIndex = 1;
        win.ToTime.Text = Format.Clock(doc.Lines[1].End - 10, true);
        Require(win.SaveButton.IsEnabled && !win.ExportButton.IsEnabled, "pending time edit blocks delivery");
        win.ToTime.Text = Format.Clock(doc.Lines[1].End, true);
        Require(!win.SaveButton.IsEnabled, "unchanged time is clean");
        win.Chinese.Text += "。";
        Require(win.SaveButton.IsEnabled && !win.ExportButton.IsEnabled && !win.Dubbed.IsEnabled, "edited edition cannot expose old video");
        win.Width = 1024;
        win.Height = 680;
        await Wait(() => player.State == VLCState.Paused && Math.Abs(player.Time - doc.Lines[1].Start) < 250,
            "source seek after editing");
        win.PlayButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        await Wait(() => player.State == VLCState.Playing && player.Time > doc.Lines[1].Start + 260, "source playback");
        await Capture(win, output, "compact", win);
        win.Close();
        Require(win.Video.Children.Count == 0, "window close detaches all native video hosts");
        Require(store.GetDraft(project)?.Cues[1].Text == doc.Lines[1].Chinese + "。", "draft retained without touching real SRT");
        var reopen = new MainWindow(store, engine) { ShowActivated = false, Width = 1230, Height = 820 };
        reopen.Show();
        await Wait(() => reopen.Lines.Items.Count == doc.Lines.Length && reopen.SaveButton.IsEnabled, "draft restored on restart");
        Require(reopen.Chinese.Text == doc.Lines[1].Chinese + "。", "restored selection and text");
        reopen.Close();
        var fresh = await engine.Open(project);
        Require(fresh.Revision == doc.Revision, "real job unchanged during review test");
        await CheckProjectSwitches(project, doc);
    }
}
