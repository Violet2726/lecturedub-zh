using System.ComponentModel;
using System.Globalization;
using System.Windows;
using System.Windows.Media;
using System.Windows.Documents;

namespace LectureDub;

// A recycled list item owns only its currently visible text layout. Selection,
// automation, keyboard navigation and scrolling stay with WPF's ListBoxItem.
internal sealed class SentenceView : FrameworkElement
{
    private static readonly Typeface Body = new("Segoe UI, Noto Sans SC, Microsoft YaHei UI, Microsoft YaHei");
    private static readonly Typeface Mono = new("Cascadia Mono, Consolas");
    private FormattedText? en, zh;
    private double width;
    private const double Gutter = 100;

    public SentenceView() => DataContextChanged += (_, e) =>
    {
        if (e.OldValue is ReviewRow old) old.PropertyChanged -= Changed;
        if (e.NewValue is ReviewRow next) next.PropertyChanged += Changed;
        ResetText();
    };

    private void Changed(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(ReviewRow.SearchHit) or nameof(ReviewRow.Query)) InvalidateVisual();
        else if (e.PropertyName != nameof(ReviewRow.Description)) ResetText();
    }

    protected override void OnPropertyChanged(DependencyPropertyChangedEventArgs e)
    {
        base.OnPropertyChanged(e);
        if (e.Property == TextElement.ForegroundProperty) InvalidateVisual();
    }

    private void ResetText()
    {
        en = zh = null;
        InvalidateMeasure();
        InvalidateVisual();
    }

    protected override void OnDpiChanged(DpiScale oldDpi, DpiScale newDpi) => ResetText();

    private Brush Color(string key) => (Brush)FindResource(key);
    private FormattedText Text(string text, Typeface face, double size, string color) =>
        new(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, face, size, Color(color), null,
            TextFormattingMode.Display, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    protected override Size MeasureOverride(Size available)
    {
        if (DataContext is not ReviewRow row || !double.IsFinite(available.Width)) return new Size();
        if (en == null || zh == null || available.Width != width)
        {
            width = available.Width;
            en = Text(row.English, Body, 14.5, "Sub");
            zh = Text(row.Chinese, Body, 16, "Text");
            en.LineHeight = 21;
            zh.LineHeight = 24;
            en.MaxTextWidth = zh.MaxTextWidth = Math.Max(1, width - Gutter - 18);
        }
        return new Size(width, Math.Ceiling(en.Height + zh.Height) + 31);
    }

    private void DrawLine(DrawingContext dc, FormattedText line, string text, Brush color, string? query, double top)
    {
        line.SetForegroundBrush(color);
        if (!string.IsNullOrEmpty(query))
        {
            int pos = 0;
            while ((pos = text.IndexOf(query, pos, StringComparison.OrdinalIgnoreCase)) >= 0)
            {
                var shape = line.BuildHighlightGeometry(new Point(Gutter, top), pos, query.Length);
                if (shape != null) dc.DrawGeometry(Color("Match"), null, shape);
                line.SetForegroundBrush(Color("MatchInk"), pos, query.Length);
                pos += query.Length;
            }
        }
        dc.DrawText(line, new Point(Gutter, top));
    }

    protected override void OnRender(DrawingContext dc)
    {
        if (DataContext is not ReviewRow row || en == null || zh == null) return;
        dc.DrawText(Text(row.Time, Mono, 12.5, "Sub"), new Point(20, 15));
        var number = Text("#" + row.Number, Mono, 11.5, "Muted");
        dc.DrawText(number, new Point(20, 40));
        if (row.Badge is { Length: > 0 } badge)
        {
            string key = row.Dirty ? "Violet" : row.Reviewed ? "Success" :
                row.Conflict ? "Coral" : row.Flagged ? "Amber" : "Violet";
            var label = Text(badge, Body, 11.5, key);
            double x = 20 + number.Width + 7;
            var point = x + label.Width < Gutter - 2 ? new Point(x, 38.5) : new Point(20, 56);
            dc.DrawText(label, point);
        }
        DrawLine(dc, en, row.English, Color("Sub"), row.Query, 12);
        DrawLine(dc, zh, row.Chinese, Color("Text"), row.Query, 17 + en.Height);
    }
}
