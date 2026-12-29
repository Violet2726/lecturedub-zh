using System.ComponentModel;
using System.IO;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace LectureDub;

internal abstract class Observable : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler? PropertyChanged;

    protected void Raise([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}

internal sealed record Draft(string Revision, Cue[] Cues);
internal sealed record Preferences(string? Storage = null, string? Last = null, int Volume = 80,
    bool Light = false, bool? Library = null, int ReadingSize = 16,
    bool? Timeline = null, double? TranscriptShare = null, double? EditorHeight = null, bool SystemFont = false);

internal sealed class Project : Observable
{
    public string Id { get; init; } = Guid.NewGuid().ToString("N");
    public required string Input { get; set; }
    public required string Output { get; init; }
    public required MediaInfo Media { get; set; }
    public Options Options { get; set; } = new();
    public string? Stop { get; set; }
    public DateTime LastOpened { get; set; } = DateTime.Now;
    public int Position { get; set; }
    public HashSet<string> Checked { get; set; } = [];
    public string? Error { get; set; }
    public string? ErrorKind { get; set; }
    public string? Revision { get; set; }
    public string? LastExport { get; set; }

    // These belong to this reader, never to the persisted document.
    internal string? CatalogVersion;
    internal string? DraftVersion;

    private string state = "ready";
    public string State
    {
        get => state;
        set
        {
            state = value;
            Raise();
            Raise(nameof(Status));
            Raise(nameof(IsBusy));
            Raise(nameof(IsRunning));
        }
    }

    private bool hasDraft;
    [JsonIgnore]
    public bool HasDraft
    {
        get => hasDraft;
        set
        {
            if (hasDraft == value) return;
            hasDraft = value;
            Raise();
            Raise(nameof(Status));
        }
    }

    // A failed open says nothing about the outcome of the last generation.
    [JsonIgnore]
    public string? OpenError
    {
        get;
        set
        {
            if (field == value) return;
            field = value;
            Raise();
            Raise(nameof(NeedsRecovery));
            Raise(nameof(Status));
        }
    }
    [JsonIgnore] public bool NeedsRecovery => OpenError != null;
    [JsonIgnore] public string Name => Path.GetFileNameWithoutExtension(Input);
    [JsonIgnore] public bool IsRunning => State is "running" or "stopping";
    [JsonIgnore] public bool IsBusy => IsRunning || State == "queued";
    [JsonIgnore] public string Duration => Format.Clock(Media.Duration);
    [JsonIgnore]
    public string Status => NeedsRecovery ? "需恢复" : State switch
    {
        "queued" => "排队中",
        "running" => "生成中",
        "stopping" => "正在停止",
        "interrupted" => "可继续",
        "failed" => "需处理",
        _ when HasDraft => "有草稿",
        "translate" => "译稿就绪",
        "align" => "配音就绪",
        "edited" => "待更新",
        "mux" => "成片就绪",
        _ => "待生成"
    };

    private ImageSource? poster;
    [JsonIgnore] public ImageSource? Poster => poster ??= Thumbnail(Media.Poster);

    internal static ImageSource? Thumbnail(string? encoded)
    {
        if (string.IsNullOrEmpty(encoded)) return null;
        try
        {
            using var data = new MemoryStream(Convert.FromBase64String(encoded));
            var image = new BitmapImage();
            image.BeginInit();
            image.CacheOption = BitmapCacheOption.OnLoad;
            image.StreamSource = data;
            image.DecodePixelWidth = 192;
            image.EndInit();
            image.Freeze();
            return image;
        }
        catch (Exception ex) when (ex is FormatException or IOException or NotSupportedException)
        {
            return null;
        }
    }

    // A verified open also binds a catalog entry that predates source fingerprints.
    public Document Confirm(Document doc)
    {
        if (doc.Media.SourceSha256 == null || Media.SourceSha256 is string id && id != doc.Media.SourceSha256)
            throw new EngineException("source", "任务库和工作稿指向不同的原片。");
        if (Media.Duration != doc.Media.Duration || Media.Width != doc.Media.Width || Media.Height != doc.Media.Height)
            throw new EngineException("cache",
                $"任务库记录为 {Media.Width}×{Media.Height}，{Format.Clock(Media.Duration, true)}。" +
                $"工作稿记录为 {doc.Media.Width}×{doc.Media.Height}，{Format.Clock(doc.Media.Duration, true)}。" +
                "时长或画幅不一致，请核对任务目录后重新载入。");
        if (Options.AudioTrack is int chosen && chosen != doc.Media.AudioOrdinal + 1)
            throw new EngineException("conflict", "任务库和工作稿的讲解音轨不同。请核对原任务，切换音轨需另建任务。");
        Media = doc.Media with { Poster = Media.Poster };
        return doc;
    }

    // Preview and delivery are valid only for the rendering options used for this edition.
    public string Edition(Document doc) => doc.Stage is "mux" or "align" && Options != doc.Options ? "edited" : doc.Stage;

    public bool HasAudio(Document? document) => !IsBusy && !NeedsRecovery &&
        document?.Stage is "align" or "mux" && document.Revision == Revision && document.Options == Options;

    // Keep the original read-shared for the active session, including the time
    // between a verified open and a later switch from the dub to the original.
    public async Task<FileStream> HoldSource(bool engineWillCheck)
    {
        FileStream? handle = null;
        try
        {
            handle = new FileStream(Input, FileMode.Open, FileAccess.Read, FileShare.Read, 65536,
                FileOptions.Asynchronous | FileOptions.SequentialScan);
            if (!engineWillCheck && Media.SourceSha256 is string expected)
            {
                var actual = await SHA256.HashDataAsync(handle);
                if (!string.Equals(Convert.ToHexString(actual), expected, StringComparison.OrdinalIgnoreCase))
                    throw new EngineException("source", "原片内容和导入时不同，请定位原片或另建任务。");
            }
            return handle;
        }
        catch (Exception ex)
        {
            handle?.Dispose();
            if (ex is IOException or UnauthorizedAccessException)
                throw new EngineException("source", "无法读取原片，请检查文件位置和占用情况。" + ex.Message);
            throw;
        }
    }

    public void RefreshName() => Raise(nameof(Name));
}

internal sealed class RecordChanged(string file)
    : IOException($"文件已在外部更改，已保留磁盘内容。请重新打开后核对。{file}");

/// <summary>Project files are independent. An interrupted write cannot discard the other projects.</summary>
internal sealed class Workspace(string directory)
{
    public static readonly string Home = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LectureDub-ZH");
    public string Root { get; } = Path.GetFullPath(directory);
    public string Runtime => Path.Combine(Root, "Runtime");

    // A separate data drive can be mounted at the per-user runtime directory.
    public string RuntimeLocation
    {
        get
        {
            var folder = new DirectoryInfo(Runtime);
            return folder.LinkTarget == null ? Runtime : folder.ResolveLinkTarget(true)?.FullName ?? Runtime;
        }
    }

    // Resolve links on existing ancestors too. A new job's leaf does not exist yet.
    private static string? Target(string path, int hops = 0)
    {
        if (hops > 32 || !IsLocal(path)) return null;
        string full = Path.GetFullPath(path);
        string parent = Path.GetPathRoot(full)!;
        foreach (var segment in full[parent.Length..].Split(Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries))
        {
            var item = new DirectoryInfo(Path.Combine(parent, segment));
            if (item.LinkTarget is not string link)
                parent = item.FullName;
            else if (Target(Path.GetFullPath(link, parent), hops + 1) is string resolved)
                parent = resolved;
            else return null;
        }
        return parent;
    }

    public bool CanStoreJobs(string path)
    {
        try
        {
            return Target(path) is string folder && Target(Runtime) is string runtime &&
                Target(AppContext.BaseDirectory) is string program &&
                !Within(runtime, folder) && !Within(program, folder);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException)
        {
            return false;
        }
    }

    public string DefaultStorage => Path.Combine(Root, "Jobs");
    private string Catalog => Path.Combine(Root, "Library");
    public string Drafts => Path.Combine(Root, "Drafts");
    private string ProjectPath(Project project) => Path.Combine(Catalog, project.Id + ".json");
    private string DraftPath(Project project) => Path.Combine(Drafts, project.Id + ".json");

    private string? settingsVersion;

    public Preferences Settings
    {
        get
        {
            var settings = Read<Preferences>(Path.Combine(Root, "preferences.json"), out settingsVersion) ?? new();
            if (settings.Storage != null && !CanStoreJobs(settings.Storage))
                throw new InvalidDataException("新任务目录不可用");
            return settings;
        }
        set => settingsVersion = Write(Path.Combine(Root, "preferences.json"), value, settingsVersion);
    }

    private static byte[]? Contents(string file)
    {
        try { return File.ReadAllBytes(file); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    private static string? Version(byte[]? bytes) =>
        bytes == null ? null : Convert.ToHexString(SHA256.HashData(bytes));

    internal static T? Read<T>(string file) where T : class => Read<T>(file, out _);

    private static T? Read<T>(string file, out string? version) where T : class
    {
        var bytes = Contents(file);
        version = Version(bytes);
        return bytes == null ? null : JsonSerializer.Deserialize<T>(bytes, Format.Json)
            ?? throw new InvalidDataException($"文件为空，已保留原件。{file}");
    }

    private static void CheckCurrent(string file, string? expected)
    {
        if (Version(Contents(file)) != expected) throw new RecordChanged(file);
    }

    private static string Write<T>(string file, T data, string? expected)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(data, Format.Json);
        string version = Version(bytes)!;
        CommitFile(file, expected, stream => stream.Write(bytes));
        return version;
    }

    private static void CommitFile(string file, string? expected, Action<FileStream> write)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        string temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                write(stream);
                stream.Flush(true);
            }
            CheckCurrent(file, expected);
            File.Move(temp, file, overwrite: expected != null);
        }
        finally { File.Delete(temp); }
    }

    public List<Project> Load(List<string> errors)
    {
        Directory.CreateDirectory(Catalog);
        List<Project> projects = [];
        foreach (string file in Directory.EnumerateFiles(Catalog, "*.json"))
        {
            try
            {
                var project = Read<Project>(file, out string? version);
                if (project == null || !Guid.TryParseExact(project.Id, "N", out _) ||
                    !StringComparer.OrdinalIgnoreCase.Equals(ProjectPath(project), file) ||
                    project.Media is not { Valid: true } ||
                    project.Options == null || project.Checked == null ||
                    project.Options.AudioTrack is int number && number != project.Media.AudioOrdinal + 1 ||
                    !IsLocal(project.Input) || !IsLocal(project.Output))
                    throw new InvalidDataException("任务记录无效");
                project.CatalogVersion = version;
                if (project.IsBusy)
                {
                    project.State = "interrupted";
                    project.ErrorKind = null;
                    project.Error = "上次退出时任务尚未完成。继续后将复用已验证的片段。";
                    try { Save(project); }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                    {
                        errors.Add($"已载入 {project.Name}，中断状态暂未写入。{ex.Message}");
                    }
                }
                project.HasDraft = File.Exists(DraftPath(project));
                projects.Add(project);
            }
            catch (Exception ex) when (ex is JsonException or IOException or UnauthorizedAccessException
                or ArgumentException or InvalidDataException)
            {
                errors.Add($"无法打开 {Path.GetFileName(file)}，原始记录已保留。{ex.Message}");
            }
        }
        return projects.OrderByDescending(p => p.LastOpened).ToList();
    }

    public void Save(Project project) =>
        project.CatalogVersion = Write(ProjectPath(project), project, project.CatalogVersion);

    public void Forget(Project project)
    {
        string file = ProjectPath(project);
        CheckCurrent(file, project.CatalogVersion);
        File.Delete(file);
        project.CatalogVersion = null;
    }

    public Draft? GetDraft(Project project)
    {
        string file = DraftPath(project);
        try
        {
            var draft = Read<Draft>(file, out project.DraftVersion);
            if (draft == null) return null;
            if (string.IsNullOrEmpty(draft.Revision) || draft.Cues == null || draft.Cues.Length == 0)
                throw new InvalidDataException();
            // Unfinished text is recoverable. Invalid time ordering breaks
            // seeking and boundary edits even before a save is attempted.
            int previousStart = -1, previousEnd = 0;
            foreach (var cue in draft.Cues)
            {
                if (cue?.Text == null || cue.Start <= previousStart || cue.End <= previousEnd ||
                    cue.End <= cue.Start || cue.End > project.Media.Duration)
                    throw new InvalidDataException();
                previousStart = cue.Start;
                previousEnd = cue.End;
            }
            return draft;
        }
        catch (Exception ex) when (ex is JsonException or InvalidDataException)
        {
            throw new InvalidDataException($"草稿无法读取，已保留原文件。请备份并检查后重新载入。{file}", ex);
        }
    }
    public string PreserveInvalidDraft(Project project)
    {
        // The file could have been repaired while the confirmation was open.
        CheckCurrent(DraftPath(project), project.DraftVersion);
        try { GetDraft(project); }
        catch (InvalidDataException)
        {
            string path = Path.Combine(Drafts, $"{project.Id}-{DateTime.Now:yyyyMMdd-HHmmss-ffff}.invalid.json");
            CheckCurrent(DraftPath(project), project.DraftVersion);
            File.Move(DraftPath(project), path);
            project.DraftVersion = null;
            project.HasDraft = false;
            return path;
        }
        throw new IOException("草稿已变化，请重新载入。");
    }

    public void StoreDraft(Project project, Draft draft)
    {
        project.DraftVersion = Write(DraftPath(project), draft, project.DraftVersion);
        project.HasDraft = true;
    }

    public void ClearDraft(Project project)
    {
        CheckCurrent(DraftPath(project), project.DraftVersion);
        // File.Delete ignores a missing file but throws if the parent has never existed.
        try { File.Delete(DraftPath(project)); }
        catch (DirectoryNotFoundException) { }
        project.DraftVersion = null;
        project.HasDraft = false;
    }

    public string ArchiveDraft(Project project, Draft draft)
    {
        CheckCurrent(DraftPath(project), project.DraftVersion);
        var path = CopyDraft(project, draft);
        ClearDraft(project);
        return path;
    }

    public string CopyDraft(Project project, Draft draft)
    {
        var path = Path.Combine(Drafts, $"{project.Id}-{DateTime.Now:yyyyMMdd-HHmmss-ffff}.srt");
        CommitFile(path, null, file =>
        {
            using var text = new StreamWriter(file, leaveOpen: true);
            for (int i = 0; i < draft.Cues.Length; i++)
            {
                var cue = draft.Cues[i];
                static string Stamp(int ms) => FormattableString.Invariant($"{ms / 3600000:00}:{ms / 60000 % 60:00}:{ms / 1000 % 60:00},{ms % 1000:000}");
                text.WriteLine($"{i + 1}\n{Stamp(cue.Start)} --> {Stamp(cue.End)}\n{cue.Text}\n");
            }
        });
        return path;
    }

    public static bool Within(string directory, string path)
    {
        var relative = Path.GetRelativePath(directory, path);
        return !Path.IsPathRooted(relative) && relative != ".." &&
            !relative.StartsWith(".." + Path.DirectorySeparatorChar, StringComparison.Ordinal);
    }

    public static bool ValidFolderName(string name)
    {
        if (string.IsNullOrWhiteSpace(name) || name.Length > 255 || name.EndsWith('.') ||
            name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0) return false;
        string device = name.Split('.')[0].TrimEnd().ToUpperInvariant();
        return device is not ("CON" or "PRN" or "AUX" or "NUL" or "CONIN$" or "CONOUT$") &&
            !(device.Length == 4 && (device[..3] is "COM" or "LPT") && "123456789¹²³".Contains(device[3]));
    }

    public static bool IsLocal(string? path) => !string.IsNullOrWhiteSpace(path) &&
        Path.IsPathFullyQualified(path) && path.Length > 2 && char.IsAsciiLetter(path[0]) &&
        path[1] == ':' && path.AsSpan(2).IndexOfAny(':', '\0') < 0 &&
        new DriveInfo(path[..3]).DriveType != DriveType.Network;
}
