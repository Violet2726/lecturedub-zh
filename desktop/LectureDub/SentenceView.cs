using System.ComponentModel;
using System.Globalization;
using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// A recycled list item owns only its currently visible text layout. Selection,
// automation, keyboard navigation and scrolling stay with WPF's ListBoxItem.
internal sealed class SentenceView : FrameworkElement
{
    private readonly Typeface body = new("Segoe UI Variable Text, Microsoft YaHei UI, Microsoft YaHei");
    private readonly Typeface mono = new("Cascadia Mono, Consolas");
    private FormattedText? en, zh;
    private double width;
    private const double Gutter = 86;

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
            en = Text(row.English, body, 14, "Sub");
            zh = Text(row.Chinese, body, 15.5, "Text");
            en.LineHeight = 20;
            zh.LineHeight = 23;
            en.MaxTextWidth = zh.MaxTextWidth = Math.Max(1, width - Gutter - 14);
        }
        return new Size(width, Math.Max(74, Math.Ceiling(en.Height + zh.Height) + 26));
    }

    private void DrawLine(DrawingContext dc, FormattedText line, string text, Brush color, string? query, double top)
    {
        line.SetForegroundBrush(color);
        if (!string.IsNullOrEmpty(query))
        {
            int pos = 0;
            while ((pos = text.IndexOf(query, pos, StringComparison.OrdinalIgnoreCase)) >= 0)
            {
                line.SetForegroundBrush(Color("Amber"), pos, query.Length);
                pos += query.Length;
            }
        }
        dc.DrawText(line, new Point(Gutter, top));
    }

    protected override void OnRender(DrawingContext dc)
    {
        if (DataContext is not ReviewRow row || en == null || zh == null) return;
        dc.DrawText(Text(row.Time, mono, 12.5, "Sub"), new Point(15, 12));
        dc.DrawText(Text("#" + row.Number, mono, 11.5, "Muted"), new Point(15, 31));
        var badge = row.Badge;
        if (badge.Length > 0)
        {
            string color = row.Dirty ? "Violet" : row.Reviewed ? "Accent" :
                row.Conflict ? "Coral" : row.Flagged ? "Amber" : "Violet";
            dc.DrawText(Text(badge, body, 11.5, color), new Point(15, 49));
        }
        DrawLine(dc, en, row.English, Color("Sub"), row.Query, 10);
        DrawLine(dc, zh, row.Chinese, Color("Text"), row.Query, 14 + en.Height);
    }
}
