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

internal sealed record MediaInfo(int Duration, int Width, int Height, string Codec,
    int? EnglishStream, long VideoShiftUs, string? Poster = null, int AudioStreams = 1)
{
    [JsonIgnore] public bool Valid => Duration > 0 && Width > 0 && Height > 0 && !string.IsNullOrWhiteSpace(Codec);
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
    Line[] Lines, byte[]? Waveform, Metric[] Stages, double? Seconds, double? PeakMib, Options Options)
{
    [JsonIgnore]
    public string? RunSummary => Seconds is double sec && Media.Duration > 0 ?
        $"上次用时 {sec:0.0} 秒    ·    RTF {sec * 1000 / Media.Duration:0.00}" +
        (PeakMib is double peak ? $"    ·    整卡峰值 {peak:0} MiB" : "") : null;
}

internal sealed record Options(
    string? English = null, string? Chinese = null, string? Reference = null, string? Glossary = null,
    bool NoSeparate = false, bool KeepOriginal = false, string Subtitles = "bilingual", double BgDb = -4);

internal sealed record EngineEvent(string Event, string? Stage, string? Device, string? Label, string? Summary,
    int Current, int Total, double? PeakMib, string? Kind, string? Message, JsonElement Data);
