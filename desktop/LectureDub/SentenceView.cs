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
    private readonly Typeface body = App.Face("Body");
    private readonly Typeface mono = App.Face("Mono");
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
            TextFormattingMode.Ideal, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    protected override Size MeasureOverride(Size available)
    {
        if (DataContext is not ReviewRow row || !double.IsFinite(available.Width)) return new Size();
        if (en == null || zh == null || available.Width != width)
        {
            width = available.Width;
            en = Text(row.English, body, 14, "Sub");
            zh = Text(row.Chinese, body, 16, "Text");
            en.LineHeight = 22;
            zh.LineHeight = 25;
            en.MaxTextWidth = zh.MaxTextWidth = Math.Max(1, width - Gutter - 18);
        }
        return new Size(width, Math.Ceiling(en.Height + zh.Height) + 29);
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
        dc.DrawText(Text(row.Time, mono, 12, "Sub"), new Point(20, 16));
        var number = Text("#" + row.Number, mono, 12, "Muted");
        dc.DrawText(number, new Point(20, 42));
        if (row.Badge is { Length: > 0 } badge)
        {
            string key = row.Dirty ? "Info" : row.Reviewed ? "Success" :
                row.Conflict ? "Coral" : row.Flagged ? "Amber" : "Info";
            var label = Text(badge, body, 12, key);
            double x = 20 + number.Width + 7;
            var point = x + label.Width < Gutter - 2 ? new Point(x, 41) : new Point(20, 56);
            dc.DrawText(label, point);
        }
        DrawLine(dc, en, row.English, Color("Sub"), row.Query, 12);
        DrawLine(dc, zh, row.Chinese, Color("Text"), row.Query, 16 + en.Height);
    }
}
