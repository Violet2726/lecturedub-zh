using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace LectureDub;

internal static class Format
{
    internal static readonly JsonSerializerOptions Json = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull
    };

    public static bool IsDigest(string? value) => value is { Length: 64 } && value.All(char.IsAsciiHexDigit);

    public static string Clock(long ms, bool fraction = false)
    {
        ms = Math.Max(ms, 0);
        var hours = ms / 3600000;
        var time = $"{ms / 60000 % 60:00}:{ms / 1000 % 60:00}";
        if (fraction) time += $".{ms % 1000:000}";
        return hours > 0 ? $"{hours:00}:{time}" : time;
    }

    public static bool TryTime(string? input, out int ms)
    {
        ms = 0;
        var parts = input?.Trim().Replace(',', '.').Split(':');
        if (parts == null || parts.Length is < 2 or > 3) return false;
        static bool Num(string v, out int n) =>
            int.TryParse(v, NumberStyles.None, CultureInfo.InvariantCulture, out n);
        var h = 0;
        var sec = parts[^1].Split('.');
        if ((parts.Length == 3 && !Num(parts[0], out h)) ||
            !Num(parts[^2], out var m) || m >= 60 ||
            !Num(sec[0], out var s) || s >= 60 || sec.Length > 2) return false;
        int f = 0;
        if (sec.Length == 2 && (sec[1].Length is 0 or > 3 || !Num(sec[1].PadRight(3, '0'), out f)))
            return false;
        long total = ((h * 60L + m) * 60 + s) * 1000 + f;
        if (total > int.MaxValue) return false;
        ms = (int)total;
        return true;
    }
}

internal sealed record AudioTrack(string Language, string Title, bool Default, bool Auxiliary, bool Recommended)
{
    public static string Label(string? code) => code switch
    {
        "eng" => "英语", "zho" or "chi" => "中文", null or "und" => "语言未标注",
        _ => code.ToUpperInvariant()
    };

    public string Description(int number) => $"{number}   {Label(Language)}" +
        (Recommended ? "   ·   推荐" : "") + (Default ? "   ·   文件默认" : "") +
        (Auxiliary ? "   ·   辅助轨" : "") + (Title.Length == 0 ? "" : "   ·   " + Title);
}

internal sealed record MediaInfo(int Duration, int Width, int Height, string Codec,
    int? EnglishStream, long VideoShiftUs, string? Poster = null, int AudioStreams = 1, string? SourceSha256 = null,
    int AudioOrdinal = 0, string? AudioLanguage = null, AudioTrack[]? AudioTracks = null)
{
    [JsonIgnore] public string AudioSummary => (AudioStreams > 1 ? $"音轨 {AudioOrdinal + 1}/{AudioStreams} · " : "") +
        AudioTrack.Label(AudioLanguage);

    public string[] TrackLabels() => AudioTracks?.Select((t, i) => t.Description(i + 1)).ToArray() ?? [];

    public MediaInfo SelectAudio(int? track)
    {
        if (track == null || track == AudioOrdinal + 1) return this;
        if (AudioTracks == null || track < 1 || track > AudioTracks.Length)
            throw new EngineException("media", "所选音轨不存在，请重新导入素材。");
        int ordinal = track.Value - 1;
        return this with { AudioOrdinal = ordinal, AudioLanguage = AudioTracks[ordinal].Language };
    }

    private static bool LanguageCode(string? code) => code is { Length: 3 } && code.All(char.IsAsciiLetterLower);

    [JsonIgnore] public bool Valid => Duration > 0 && Width > 0 && Height > 0 &&
        AudioOrdinal >= 0 && AudioOrdinal < AudioStreams && (AudioLanguage == null || LanguageCode(AudioLanguage)) &&
        (AudioTracks == null || AudioTracks.Length == AudioStreams && AudioTracks.All(t =>
            t != null && LanguageCode(t.Language) && t.Title != null) && AudioTracks.Count(t => t.Recommended) == 1 &&
            AudioTracks[AudioOrdinal].Language == AudioLanguage) &&
        !string.IsNullOrWhiteSpace(Codec) && (SourceSha256 == null || Format.IsDigest(SourceSha256));
}

internal sealed record Cue(int Start, int End, string Text);
internal sealed record Evidence(string Code, string Level, string Message, string Expected, string Observed);
internal sealed record Listen(string? Transcript, bool Suspect, bool Limit);

internal sealed record Line(int Index, int Start, int End, string English, string Chinese, string Spoken,
    int[] Sources, string[] Notes, Evidence[] TranslationChecks, Listen Qc, double? Speed,
    int? SpeechEnd, int? RawMs, int? FittedMs, int? Take, string Identity, bool Manual, bool CustomSpoken = false);

internal sealed record Metric(string Stage, string? Summary, double Seconds, double? PeakMib,
    int? Generated, int? Total, bool? Cached);

internal sealed record Document(string Revision, string Stage, MediaInfo Media, string Warning, Cue[] English,
    Line[] Lines, byte[]? Waveform, Metric[] Stages, double? Seconds, double? PeakMib, Options Options, string Edition)
{
    // These invariants are required by binary-search navigation, source editing and draft binding.
    internal bool IsValid()
    {
        if (Media is not { Valid: true, SourceSha256: not null } || !Format.IsDigest(Revision) || string.IsNullOrEmpty(Edition) ||
            Options?.AudioTrack is int choice && choice != Media.AudioOrdinal + 1 ||
            Stage is not ("source" or "edited" or "translate" or "align" or "mux") || Options == null ||
            Lines == null || English == null || Stages == null ||
            Stages.Any(s => s == null || string.IsNullOrEmpty(s.Stage) || s.Seconds < 0) ||
            Waveform is { Length: > 96 * 1024 } || (Stage != "source" && Lines.Length == 0)) return false;
        int end = 0;
        foreach (var cue in English)
        {
            if (cue == null || cue.Start < end || cue.End <= cue.Start || cue.End > Media.Duration ||
                string.IsNullOrWhiteSpace(cue.Text)) return false;
            end = cue.End;
        }
        end = 0;
        for (int i = 0; i < Lines.Length; i++)
        {
            var line = Lines[i];
            if (line == null || line.Index != i + 1 || line.Start < end || line.End <= line.Start ||
                line.End > Media.Duration || string.IsNullOrWhiteSpace(line.Chinese) ||
                !Format.IsDigest(line.Identity) || line.English == null || line.Spoken == null ||
                line.Qc == null || line.Notes == null || line.TranslationChecks == null ||
                line.TranslationChecks.Any(e => e == null) || line.Sources == null ||
                line.Sources.Any(n => (uint)n >= (uint)English.Length)) return false;
            end = line.End;
        }
        return true;
    }

    [JsonIgnore]
    public string? RunSummary => Seconds is double sec && Media.Duration > 0 ?
        $"生成用时 {sec:0.0} 秒    ·    RTF {sec * 1000 / Media.Duration:0.00}" +
        (PeakMib is double peak ? $"    ·    整卡峰值 {peak:0} MiB" : "") : null;
}

internal sealed record Options(
    string? English = null, string? Chinese = null, string? Reference = null, string? Glossary = null,
    bool NoSeparate = false, bool KeepOriginal = false, string Subtitles = "bilingual", double BgDb = -4,
    int? AudioTrack = null);

internal sealed record Delivery(string Version, string Edition, string Revision, bool AiDub,
    Dictionary<string, string> Sha256)
{
    public bool Matches(Document doc, bool voice)
    {
        string[] files = voice ? ["dubbed.mp4", "en.srt", "zh.srt", "mandarin.wav"] :
            ["dubbed.mp4", "en.srt", "zh.srt"];
        return AiDub && !string.IsNullOrEmpty(Version) && Edition == doc.Edition && Revision == doc.Revision &&
            Sha256?.Count == files.Length && files.All(name => Sha256.TryGetValue(name, out var hash) && Format.IsDigest(hash));
    }
}

internal sealed record EngineEvent(JsonElement Protocol, string Event, string? Stage, string? Device, string? Label, string? Summary,
    int Current, int Total, double? PeakMib, string? Kind, string? Message, JsonElement Data);
