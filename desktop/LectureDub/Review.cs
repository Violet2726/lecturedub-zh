namespace LectureDub;

internal sealed class ReviewRow(Line original, bool marked) : Observable
{
    public Line Original { get; } = original;
    public int Index => Original.Index;
    public string Number => Index.ToString("000");
    public string English => Original.English;
    public string Chinese => Value.Text;
    public string Time => Format.Clock(Value.Start);
    public string TimeRange => $"{Format.Clock(Value.Start, true)} – {Format.Clock(Value.End, true)}";
    public bool Reviewed { get; private set; } = marked;
    public bool Conflict => Original.TranslationChecks.Any(x => x.Level == "conflict");
    public bool Flagged => Original.Notes.Length != 0;
    public bool Dirty => Value.Text != Original.Chinese || Value.Start != Original.Start || Value.End != Original.End;
    public bool SearchHit { get; private set; }
    public void SetHit(bool active)
    {
        if (SearchHit == active) return;
        SearchHit = active;
        Raise(nameof(SearchHit));
    }
    public bool Modified => Original.Manual || Original.CustomSpoken || Dirty;
    public bool NeedsReview => Flagged && !Reviewed;
    public Cue Value { get; private set; } = new(original.Start, original.End, original.Chinese);
    public string Badge => Dirty ? "未保存" : Reviewed ? "已核对" : Conflict ? "语义" :
        Original.Qc.Suspect || Original.Qc.Limit ? "回听" :
        Original.Speed > 1.45 ? "语速" : Flagged ? "复核" : Modified ? "已修改" : "";
    public string Hint => Dirty ? "保存后将重新核对译文，生成后更新录音。" :
        Flagged ? string.Join("\n", Original.Notes) : TimeRange;

    public void Change(Cue cue)
    {
        bool dirty = Dirty;
        var previous = Value;
        Value = cue;
        if (Dirty) Reviewed = false;
        if (dirty != Dirty || previous.Start != cue.Start || previous.End != cue.End) Raise(string.Empty);
        else if (previous.Text != cue.Text) Raise(nameof(Chinese));
    }

    public void Mark(bool value)
    {
        Reviewed = value;
        Raise(string.Empty);
    }

    public bool Matches(string filter, string query)
    {
        if (filter == "review" && !NeedsReview || filter == "marked" && !Reviewed ||
            filter == "edited" && !Modified) return false;
        if (string.IsNullOrWhiteSpace(query)) return true;
        if (query[0] == '#' && int.TryParse(query.AsSpan(1), out var number)) return Index == number;
        return English.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            Chinese.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            Original.Spoken.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            (Original.Qc.Transcript?.Contains(query, StringComparison.OrdinalIgnoreCase) ?? false) ||
            Original.Notes.Any(n => n.Contains(query, StringComparison.OrdinalIgnoreCase));
    }

    public static int? Invalid(IReadOnlyList<ReviewRow> rows, int duration)
    {
        int end = 0;
        for (int i = 0; i < rows.Count; i++)
        {
            var cue = rows[i].Value;
            if (cue.Start < end) return i > 0 && rows[i-1].Dirty && !rows[i].Dirty ? i-1 : i;
            if (cue.End > duration || cue.End <= cue.Start ||
                string.IsNullOrWhiteSpace(cue.Text) || cue.Text.Contains("-->")) return i;
            end = cue.End;
        }
        return null;
    }

    // Search unfiltered timestamps. A pause has no active line.
    public static int At(IReadOnlyList<ReviewRow> rows, int ms)
    {
        int lo = 0, hi = rows.Count;
        while (lo < hi)
        {
            int i = (lo + hi) / 2;
            if (rows[i].Value.Start <= ms) lo = i + 1;
            else hi = i;
        }
        return lo > 0 && ms < rows[lo - 1].Value.End ? lo - 1 : -1;
    }
}
