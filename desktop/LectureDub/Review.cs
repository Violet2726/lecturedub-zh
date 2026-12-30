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
    public bool Conflict => Flagged && Original.TranslationChecks.Any(x => x.Level == "conflict");
    public bool Flagged => !Dirty && Original.Notes.Length != 0;
    public bool Dirty => Value.Text != Original.Chinese || Value.Start != Original.Start || Value.End != Original.End;
    public string Description => $"第{Index}句，{TimeRange}，{Assessment}。{Chinese} {English}";
    public string? Query { get; private set; }
    public bool SearchHit => Query != null;
    public void SetHit(string? value)
    {
        if (Query == value) return;
        bool wasHit = SearchHit;
        Query = value;
        Raise(wasHit == SearchHit ? nameof(Query) : nameof(SearchHit));
    }
    public bool Modified => Original.Manual || Original.CustomSpoken || Dirty;
    public bool NeedsReview => Flagged && !Reviewed;
    public Cue Value { get; private set; } = new(original.Start, original.End, original.Chinese);
    public string Badge => Dirty ? "未保存" : Reviewed ? "已核对" : Conflict ? "语义" :
        Original.Qc.Suspect || Original.Qc.Limit ? "回听" :
        Original.Speed > 1.45 ? "语速" : Flagged ? "复核" : Modified ? "已修改" : "";
    // A saved script, a recording and a recognizer transcript are independent evidence.
    public string Assessment => Dirty ? "修改待保存 · 尚未检查" :
        Reviewed ? Original.RawMs == null ? "译稿已核对" : "本版已核对" :
        Flagged ? Original.Notes[0] + (Original.Notes.Length > 1 ? $"  +{Original.Notes.Length - 1}" : "") :
        Original.RawMs == null ? "译文暂无疑点 · 尚未配音" :
        string.IsNullOrWhiteSpace(Original.Qc.Transcript) ? "配音尚无回听结果" : "机检暂无疑点 · 待人工核对";
    public string Hint => $"#{Number}   {TimeRange}\n" + (Dirty ? "保存后检查译文，重新生成后更新录音。" :
        Flagged ? (Reviewed ? Assessment + "\n" : "") + string.Join("\n", Original.Notes) : Assessment);

    public void Change(Cue cue)
    {
        bool dirty = Dirty;
        var previous = Value;
        Value = cue;
        if (Dirty) Reviewed = false;
        if (dirty != Dirty || previous.Start != cue.Start || previous.End != cue.End) Raise(string.Empty);
        else if (previous.Text != cue.Text)
        {
            Raise(nameof(Chinese));
            Raise(nameof(Description));
        }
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
        if (English.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            Chinese.Contains(query, StringComparison.OrdinalIgnoreCase)) return true;
        if (Dirty) return false;
        return Original.Spoken.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            (Original.Qc.Transcript?.Contains(query, StringComparison.OrdinalIgnoreCase) ?? false) ||
            Original.Notes.Any(n => n.Contains(query, StringComparison.OrdinalIgnoreCase));
    }

    public static int? Invalid(IReadOnlyList<ReviewRow> rows, int duration)
    {
        int end = 0;
        for (int i = 0; i < rows.Count; i++)
        {
            var cue = rows[i].Value;
            if (cue.Start < end) return i > 0 && rows[i - 1].Dirty && !rows[i].Dirty ? i - 1 : i;
            if (cue.End > duration || cue.End <= cue.Start ||
                string.IsNullOrWhiteSpace(cue.Text) || cue.Text.Contains("-->") || cue.Text.AsSpan().ContainsAny('\r', '\n', '\0')) return i;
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

// Keep a bounded edit history for the current unsaved document, including moves
// between sentences. A continuous typing gesture is one reversible operation.
internal sealed class EditHistory
{
    private sealed record Change(int Index, Cue Before, Cue After);
    private readonly List<Change> edits = [];
    private int position;
    private long? typing;

    public bool CanUndo => position > 0;
    public bool CanRedo => position < edits.Count;

    public void Clear()
    {
        edits.Clear();
        position = 0;
        typing = null;
    }

    public void Add(int index, Cue before, Cue after, long? typedAt = null)
    {
        if (before == after) return;
        if (CanRedo) edits.RemoveRange(position, edits.Count - position);
        if (typedAt.HasValue && typing.HasValue && typedAt.Value - typing.Value < 800 &&
            CanUndo && edits[^1].Index == index && edits[^1].After == before)
        {
            before = edits[^1].Before;
            edits.RemoveAt(--position);
        }
        if (before != after)
        {
            edits.Add(new Change(index, before, after));
            if (edits.Count > 150) edits.RemoveAt(0);
            position = edits.Count;
        }
        typing = typedAt;
    }

    public (int Index, Cue Value)? Step(bool redo)
    {
        typing = null;
        if (redo ? !CanRedo : !CanUndo) return null;
        var change = edits[redo ? position++ : --position];
        return (change.Index, redo ? change.After : change.Before);
    }
}
