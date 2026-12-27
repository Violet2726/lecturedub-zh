using System.Globalization;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace LectureDub;

/// <summary>A fixed-size overview of source speech. Drawing cost is bounded by screen width.</summary>
internal sealed class Timeline : FrameworkElement
{
    private static SolidColorBrush Color(string hex)
    {
        var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(hex)!;
        brush.Freeze();
        return brush;
    }

    private static readonly SolidColorBrush Wave = Color("#638496"), Highlight = Color("#71E4CA"),
        Label = Color("#99A9BE"), Rule = Color("#3A4556"), Risk = Color("#FFCB80"),
        Active = Color("#283E42"), Pending = Color("#B6AEFF"), Neutral = Color("#42566C");
    private static readonly Pen Hair = new(Rule, 1), Playhead = new(Brushes.White, 1.4);
    private readonly Typeface face = new("Consolas");
    private int length, position;
    private double left, visible;
    private byte[] wave = [];
    private IReadOnlyList<ReviewRow> rows = [];
    private ReviewRow? selected;
    private readonly DrawingVisual content = new();
    private readonly DrawingVisual cursor = new();

    public Timeline()
    {
        AddVisualChild(content);
        AddVisualChild(cursor);
        ClipToBounds = true;
        Focusable = true;
        Cursor = Cursors.Hand;
        SizeChanged += (_,_) => Redraw();
    }

    protected override int VisualChildrenCount => 2;
    protected override Visual GetVisualChild(int index) => index == 0 ? content : cursor;
    public event Action<int>? Seek;
    public event Action<double>? ZoomChanged;

    public void Reset(int duration, byte[] samples, IReadOnlyList<ReviewRow> lines)
    {
        length = duration;
        rows = lines;
        wave = samples;
        selected = null;
        left = position = 0;
        visible = length;
        ZoomChanged?.Invoke(1);
        Redraw();
    }

    public void Select(ReviewRow? row)
    {
        selected = row;
        Redraw();
    }

    public void Move(int ms)
    {
        position = Math.Clamp(ms, 0, length);
        if (position < left || position > left + visible)
        {
            left = Math.Clamp(position - visible * .25, 0, length - visible);
            Redraw();
        }
        else PaintCursor();
    }

    public void Zoom(double factor, double? at = null)
    {
        if (length == 0) return;
        double pivot = at ?? position;
        double ratio = (pivot - left) / visible;
        visible = Math.Clamp(visible / factor, Math.Min(length, Math.Max(8000, length / 64.0)), length);
        left = Math.Clamp(pivot - ratio * visible, 0, length - visible);
        ZoomChanged?.Invoke(length / visible);
        Redraw();
    }

    private int TimeAt(double x) => (int)Math.Clamp(Math.Round(left + visible * x / Math.Max(ActualWidth, 1)), 0, length);
    private double X(double ms) => (ms - left) * ActualWidth / visible;

    protected override void OnMouseWheel(MouseWheelEventArgs e)
    {
        Zoom(e.Delta > 0 ? 1.5 : 1 / 1.5, TimeAt(e.GetPosition(this).X));
        e.Handled = true;
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        if (length <= 0) return;
        Focus();
        CaptureMouse();
        Move(TimeAt(e.GetPosition(this).X));
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        if (!IsMouseCaptured) return;
        Move(TimeAt(e.GetPosition(this).X));
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        if (!IsMouseCaptured) return;
        ReleaseMouseCapture();
        Seek?.Invoke(TimeAt(e.GetPosition(this).X));
        e.Handled = true;
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (e.Key is Key.Left or Key.Right)
        {
            Seek?.Invoke(Math.Clamp(position + (e.Key == Key.Left ? -1 : 1) *
                (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift) ? 1000 : 100), 0, length));
            e.Handled = true;
        }
    }

    private void PaintCursor()
    {
        using var dc = cursor.RenderOpen();
        if (visible <= 0) return;
        double x = X(position);
        dc.DrawLine(Playhead, new Point(x, 13), new Point(x, ActualHeight));
        dc.DrawRoundedRectangle(Brushes.White, null, new Rect(x - 4, 12, 8, 5), 1.5, 1.5);
    }

    public void Redraw()
    {
        using var dc = content.RenderOpen();
        PaintCursor();
        double w = ActualWidth, h = ActualHeight;
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(0,0,w,h));
        if (w < 12 || h < 32 || visible <= 0) return;
        double scale = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        double step = new[] { 1000,2000,5000,10000,15000,30000,60000,120000,300000,600000,1800000,3600000 }
            .FirstOrDefault(s => s * w / visible >= 92, 3600000);
        for (double t = Math.Floor(left / step) * step; t <= left + visible; t += step)
        {
            double x = X(t);
            var label = new FormattedText(Format.Clock((int)t), CultureInfo.InvariantCulture, FlowDirection.LeftToRight,
                face, 11, Label, scale);
            if (x >= 0 && x + label.Width < w) dc.DrawText(label, new Point(x + 1, 0));
            for (int j = 0; j < 5; j++)
            {
                double tick = X(t + step * j / 5);
                dc.DrawLine(Hair, new Point(tick, j == 0 ? 14 : 17), new Point(tick, 20));
            }
        }
        double a = -2, b = -2;
        if (selected != null)
        {
            a = X(selected.Value.Start);
            b = X(selected.Value.End);
            if (b > a) dc.DrawRectangle(Active, null, new Rect(a, 21, b - a, h - 21));
        }
        double mid = (h + 14) / 2;
        dc.DrawLine(Hair, new Point(0, mid), new Point(w, mid));
        for (int x = 0; wave.Length > 0 && x < w; x += 3)
        {
            int first = Math.Min(wave.Length - 1, (int)(TimeAt(x) * (double)wave.Length / length));
            int last = Math.Min(wave.Length, (int)(TimeAt(x+3) * (double)wave.Length / length));
            int amp = wave[first];
            for (int i = first + 1; i < last; i++) amp = Math.Max(amp, wave[i]);
            double size = Math.Max(1.5, (h - 32) * amp / 255);
            dc.DrawRoundedRectangle(x >= a && x < b ? Highlight : Wave, null,
                new Rect(x, mid - size / 2, 1.9, size), 0.8, 0.8);
        }
        foreach (var row in rows)
        {
            var start = X(row.Value.Start);
            if (start > w) break;
            var end = X(row.Value.End);
            if (end < 0) continue;
            var brush = row == selected ? Highlight : row.Dirty ? Pending : row.NeedsReview ? Risk : Neutral;
            dc.DrawRoundedRectangle(brush, null, new Rect(start, h - 6, Math.Max(1, end - start - 2), 4), 1.5, 1.5);
        }
    }
}
