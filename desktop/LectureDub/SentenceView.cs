using System.ComponentModel;
using System.Windows.Controls.Primitives;
using System.Globalization;
using System.Windows;
using System.Windows.Documents;
using System.Windows.Media;
using System.Windows.Media.TextFormatting;

namespace LectureDub;

// A recycled list item owns only its currently visible text layout. Selection,
// automation, keyboard navigation and scrolling stay with WPF's ListBoxItem.
internal sealed class SentenceView : FrameworkElement
{
    private readonly Typeface mono = App.Face("Mono");
    private readonly List<(TextLine Line, Point Origin, string Text, int Start)> lines = [];
    private double width, height;
    private bool stacked;
    private double TextLeft => stacked ? 20 : 84;
    private double Pixel(double value)
    {
        double scale = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        return Math.Round(value * scale) / scale;
    }

    public SentenceView()
    {
        DataContextChanged += (_, e) =>
        {
            if (e.OldValue is ReviewRow old) old.PropertyChanged -= Changed;
            if (e.NewValue is ReviewRow next) next.PropertyChanged += Changed;
            ResetText();
        };
        Unloaded += (_, _) => ResetText();
    }

    private void Changed(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(ReviewRow.SearchHit) or nameof(ReviewRow.Query)) InvalidateVisual();
        else if (e.PropertyName != nameof(ReviewRow.Description)) ResetText();
    }

    protected override void OnPropertyChanged(DependencyPropertyChangedEventArgs e)
    {
        base.OnPropertyChanged(e);
        if (e.Property == TextElement.FontSizeProperty || e.Property == TextElement.FontFamilyProperty ||
            e.Property == TextElement.ForegroundProperty) ResetText();
        else if (e.Property == Selector.IsSelectedProperty) InvalidateVisual();
    }

    private void ResetText()
    {
        ReleaseLines();
        InvalidateMeasure();
        InvalidateVisual();
    }

    protected override void OnDpiChanged(DpiScale oldDpi, DpiScale newDpi) => ResetText();

    private Brush Color(string key) => (Brush)FindResource(key);
    private FormattedText Text(string text, Typeface face, double size, string color) =>
        new(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, face, size, Color(color), null,
            TextFormattingMode.Ideal, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    internal static double Leading(double size) => Math.Ceiling(size * 1.5);

    private void ReleaseLines()
    {
        foreach (var item in lines) item.Line.Dispose();
        lines.Clear();
    }

    protected override Size MeasureOverride(Size available)
    {
        if (DataContext is not ReviewRow row || !double.IsFinite(available.Width)) return new Size();
        if (lines.Count == 0 || width != available.Width)
        {
            ReleaseLines();
            width = available.Width;
            double size = TextElement.GetFontSize(this);
            // Stack the time and number above the text if fewer than 17 ideographs would fit.
            stacked = width - 105 < 17 * size;
            height = stacked ? 26 : 9;
            Format(row.Chinese, size, Color("Text"));
            if (row.English.Length > 0)
            {
                height += 4;
                Format(row.English, size - 2, Color("SourceInk"));
            }
            // Gutter metadata never changes a paragraph's height on approval.
            height = Math.Max(Math.Ceiling(height) + 9, stacked ? 48 : 64);
        }
        // This item wraps to its viewport. Reporting a preferred width makes
        // VirtualizingStackPanel retain the widest recycled row after a resize.
        return new Size(0, height);
    }

    private void Format(string text, double size, Brush brush)
    {
        var run = new Ink(App.Body, size, brush) { PixelsPerDip = VisualTreeHelper.GetDpi(this).PixelsPerDip };
        var source = new Caption(text, run) { PixelsPerDip = run.PixelsPerDip };
        var paragraph = new Paragraph(run);
        var cache = new TextRunCache(); // Shared only within this immutable paragraph.
        double measure = Math.Max(1, width - TextLeft - 18);
        void Add(TextLine line, int start)
        {
            // Round the whole baseline. Keep the shaped advances and hit boxes.
            var origin = new Point(Pixel(TextLeft), Pixel(height + line.Baseline) - line.Baseline);
            lines.Add((line, origin, text, start));
            height += line.Height;
        }

        for (int start = 0; start < text.Length;)
        {
            using var previous = start == 0 ? null : lines[^1].Line.GetTextLineBreak();
            var line = App.Formatter.FormatLine(source, start, measure, paragraph, previous, cache);
            // For a few isolated characters or one short English word, try
            // one earlier break. Prefer an existing clause boundary.
            int tail = text.Length - start - line.Length;
            if (tail is > 0 and <= 10 && line.Width >= 12 * size &&
                (tail <= 3 || !text.AsSpan(^tail).ContainsAnyExceptInRange('!', '~')))
            {
                double target = line.Width - 4 * size;
                int stop = text.AsSpan(start, line.Length - 1).LastIndexOfAny("，。；：！？");
                if (stop >= 0)
                {
                    double clause = line.GetDistanceFromCharacterHit(new CharacterHit(start + stop, 1));
                    if (clause > line.Width * .6 && clause < line.Width - 2 * size) target = clause;
                }
                // An unbroken identifier that fits the original line takes
                // precedence over balance. Never force a new break inside it.
                var first = App.Formatter.FormatLine(source, start, target,
                    new Paragraph(run, TextWrapping.WrapWithOverflow), previous, cache);
                if (first.Length < line.Length && !first.HasOverflowed)
                {
                    int next = start + first.Length;
                    using var split = first.GetTextLineBreak();
                    var last = App.Formatter.FormatLine(source, next, measure, paragraph, split, cache);
                    if (next + last.Length >= text.Length && first.Width >= last.Width && !last.HasOverflowed)
                    {
                        line.Dispose();
                        Add(first, start);
                        Add(last, next);
                        break;
                    }
                    last.Dispose();
                }
                first.Dispose();
            }
            Add(line, start);
            start += line.Length;
        }
    }

    private sealed class Caption(string text, Ink run) : TextSource
    {
        public override TextRun GetTextRun(int index) => index < text.Length
            ? new TextCharacters(text, index, text.Length - index, run) : new TextEndOfParagraph(1);
        public override TextSpan<CultureSpecificCharacterBufferRange> GetPrecedingText(int limit) =>
            new(limit, new CultureSpecificCharacterBufferRange(run.CultureInfo, new CharacterBufferRange(text, 0, limit)));
        public override int GetTextEffectCharacterIndexFromTextSourceCharacterIndex(int index) => index;
    }

    private sealed class Ink(Typeface face, double size, Brush brush) : TextRunProperties
    {
        public override Typeface Typeface => face;
        public override double FontRenderingEmSize => size;
        public override double FontHintingEmSize => size;
        public override Brush ForegroundBrush => brush;
        public override Brush? BackgroundBrush => null;
        public override CultureInfo CultureInfo => CultureInfo.CurrentUICulture;
        public override TextDecorationCollection? TextDecorations => null;
        public override TextEffectCollection? TextEffects => null;
    }

    private sealed class Paragraph(Ink ink, TextWrapping wrapping = TextWrapping.Wrap) : TextParagraphProperties
    {
        public override TextRunProperties DefaultTextRunProperties => ink;
        public override double LineHeight => Leading(ink.FontRenderingEmSize);
        public override FlowDirection FlowDirection => FlowDirection.LeftToRight;
        public override TextAlignment TextAlignment => TextAlignment.Left;
        public override TextWrapping TextWrapping => wrapping;
        public override TextMarkerProperties? TextMarkerProperties => null;
        public override bool FirstLineInParagraph => true;
        public override double Indent => 0;
    }

    // Keep exact times and diagnostics on the gutter, out of the reading column.
    protected override HitTestResult? HitTestCore(PointHitTestParameters test)
    {
        Point p = test.HitPoint;
        return (stacked ? p.Y < 26 : p.X < TextLeft) ? new PointHitTestResult(this, p) : null;
    }

    protected override void OnRender(DrawingContext dc)
    {
        if (DataContext is not ReviewRow row) return;
        bool selected = Selector.GetIsSelected(this);
        string tint = selected ? "Accent" : "Muted";
        var time = Text(row.Time, mono, 12, tint);
        var number = Text("#" + row.Number, mono, 12, tint);
        string badge = row.Reviewed ? "" : row.Badge;
        void Draw(FormattedText value, double x, double y) =>
            dc.DrawText(value, new Point(Pixel(x), Pixel(y + value.Baseline) - value.Baseline));
        double timeTop = 9 + (Leading(TextElement.GetFontSize(this)) - time.Height) / 2;
        double numberTop = timeTop + (badge.Length == 0 ? 22 : 16);
        if (stacked)
        {
            Draw(time, 20, 7);
            Draw(number, 32 + time.Width, 7);
        }
        else
        {
            Draw(time, 68 - time.Width, timeTop);
            if (selected || row.SearchHit) Draw(number, 68 - number.Width, numberTop);
        }
        if (row.Reviewed)
        {
            // Approved cues can fill the whole viewport. Keep the number in
            // place and leave the text label to the tooltip and screen reader.
            double x = stacked ? 36 + time.Width + number.Width : selected || row.SearchHit ? 49 - number.Width : 52;
            dc.PushTransform(new MatrixTransform(2d / 3, 0, 0, 2d / 3, Pixel(x), Pixel(stacked ? 6 : numberTop - 1)));
            dc.DrawGeometry(null, new Pen(Color("Success"), 2.6), (Geometry)FindResource("Icon.Check"));
            dc.Pop();
        }
        else if (badge.Length > 0)
        {
            string key = row.Dirty ? "Info" : row.Conflict ? "Coral" : row.Flagged ? "Amber" : "Info";
            var label = Text(badge, App.Body, 12, key);
            Draw(label, stacked ? 46 + number.Width + time.Width : 68 - label.Width, stacked ? 6 : numberTop + (selected || row.SearchHit ? 15 : 3));
        }
        // A hit can span a soft wrap. Locate it once, then ask each participating
        // line for the exact glyph bounds without changing kerning or line breaks.
        int match = -1;
        var query = row.Query;
        var highlight = query == null ? null : Color("Match");
        foreach (var (line, origin, text, start) in lines)
        {
            if (!string.IsNullOrEmpty(query))
            {
                if (start == 0) match = text.IndexOf(query, StringComparison.OrdinalIgnoreCase);
                int limit = Math.Min(start + line.Length, text.Length);
                while (match >= 0 && match < limit)
                {
                    int first = Math.Max(match, start), end = match + query.Length;
                    foreach (var box in line.GetTextBounds(first, Math.Min(end, limit) - first))
                    {
                        var rect = box.Rectangle;
                        rect.Offset((Vector)origin);
                        if (SystemParameters.HighContrast)
                            dc.DrawLine(new Pen(Color("Text"), 1), rect.BottomLeft, rect.BottomRight);
                        else dc.DrawRoundedRectangle(highlight, null, rect, 2, 2);
                    }
                    if (end > limit) break;
                    match = text.IndexOf(query, end, StringComparison.OrdinalIgnoreCase);
                }
            }
            line.Draw(dc, origin, InvertAxes.None);
        }
    }
}
