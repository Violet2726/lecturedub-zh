using System.Globalization;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace LectureDub;

/// <summary>Local time scale over an absolute overview. Dragging is provisional up to release.</summary>
internal sealed class Timeline : FrameworkElement
{
    private static SolidColorBrush Color(string hex)
    {
        var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(hex)!;
        brush.Freeze();
        return brush;
    }

    private static readonly SolidColorBrush Wave = Color("#648895"), Highlight = Color("#67E3C2"),
        Label = Color("#9CAABA"), Rule = Color("#35404B"), Risk = Color("#F4BD70"),
        Active = Color("#1B4142"), Pending = Color("#B7A7FF"), Neutral = Color("#26303C"),
        Ink = Color("#101E20"), Surface = Color("#141A21");
    private static readonly Pen Hair = new(Rule, 1), Playhead = new(Brushes.White, 1.3);
    private static readonly Typeface Mono = new("Cascadia Mono, Consolas");
    private static readonly Typeface Body = new("Segoe UI Variable Text, Microsoft YaHei UI");
    private readonly DrawingVisual content = new(), cursor = new();
    private int length, position;
    private bool redrawPending;
    private double left, visible;
    private byte[] wave = [];
    private IReadOnlyList<ReviewRow> rows = [];
    private ReviewRow? selected;
    private enum Gesture { None, Seek, Overview, Start, End }
    private Gesture gesture;
    private int tentative, grabOffset;

    public Timeline()
    {
        AddVisualChild(content);
        AddVisualChild(cursor);
        ClipToBounds = true;
        Focusable = true;
        Cursor = Cursors.Hand;
        SizeChanged += (_, _) => Redraw();
        IsVisibleChanged += (_, _) => Redraw();
        IsKeyboardFocusedChanged += (_, _) => PaintCursor();
    }

    protected override int VisualChildrenCount => 2;
    protected override Visual GetVisualChild(int index) => index == 0 ? content : cursor;
    public event Action<int>? Seek;
    public event Action<double>? ZoomChanged;
    public event Action? ScrubStarted;
    public event Action<bool, int>? SetBoundary;
    private bool canEdit;
    public bool CanEdit
    {
        get => canEdit;
        set
        {
            if (canEdit == value) return;
            canEdit = value;
            if (!value) CancelGesture();
            Redraw();
        }
    }
    private double OverviewTop => ActualHeight - 13;
    private double DefaultSpan => Math.Min(length, 36000);
    private int TimeAt(double x) => (int)Math.Clamp(Math.Round(left + visible * x / Math.Max(1, ActualWidth)), 0, length);
    private double X(double ms) => (ms - left) * ActualWidth / visible;

    public void Reset(int duration, byte[]? samples, IReadOnlyList<ReviewRow> lines)
    {
        CancelGesture();
        rows = lines;
        selected = null;
        // A text-only commit keeps the existing recording and viewport.
        if (samples == null && length == duration) return;
        length = duration;
        wave = samples ?? [];
        left = position = 0;
        Window(DefaultSpan, 0);
    }

    private void Window(double span, double origin)
    {
        visible = Math.Clamp(span, Math.Min(2000, length), length);
        left = Math.Clamp(origin, 0, length - visible);
        ZoomChanged?.Invoke(visible > 0 ? length / visible : 1);
        Redraw();
    }

    public void Select(ReviewRow? row)
    {
        selected = row;
        if (row != null && visible < length && (row.Value.Start < left || row.Value.End > left + visible))
            left = Math.Clamp(row.Value.Start - visible * .28, 0, length - visible);
        Redraw();
    }

    public void Move(int ms)
    {
        position = Math.Clamp(ms, 0, length);
        if (position < left || position > left + visible)
            Window(visible, position - visible * .28);
        else PaintCursor();
    }

    public void FocusSelection()
    {
        if (selected == null) { Window(DefaultSpan, position - DefaultSpan * .35); return; }
        var cue = selected.Value;
        double span = Math.Max(5000, (cue.End - cue.Start) * 2.4);
        Window(span, (cue.Start + (double)cue.End - span) / 2);
    }

    public void Zoom(double factor, double? at = null)
    {
        if (length == 0 || factor <= 0) return;
        double pivot = at ?? Math.Clamp(position, left, left + visible);
        double span = Math.Clamp(visible / factor, Math.Min(2000, length), length);
        Window(span, pivot - (pivot - left) * span / visible);
    }

    protected override void OnMouseWheel(MouseWheelEventArgs e)
    {
        if (IsMouseCaptured || length == 0) return;
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
            Window(visible, left - Math.Sign(e.Delta) * visible * .24);
        else Zoom(e.Delta > 0 ? 1.5 : 1 / 1.5, TimeAt(e.GetPosition(this).X));
        e.Handled = true;
    }

    private Gesture Hit(Point p)
    {
        if (p.Y >= OverviewTop) return Gesture.Overview;
        if (!CanEdit || selected == null || p.Y < 16 || visible == 0) return Gesture.Seek;
        double a = X(selected.Value.Start), b = X(selected.Value.End);
        if (b - a < 16) return Gesture.Seek;
        if (Math.Abs(p.X - a) < 6) return Gesture.Start;
        if (Math.Abs(p.X - b) < 6) return Gesture.End;
        return Gesture.Seek;
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        if (length <= 0) return;
        Focus();
        var p = e.GetPosition(this);
        gesture = Hit(p);
        if (!CaptureMouse()) { gesture = Gesture.None; return; }
        ScrubStarted?.Invoke();
        grabOffset = gesture switch
        {
            Gesture.Start => selected!.Value.Start - TimeAt(p.X),
            Gesture.End => selected!.Value.End - TimeAt(p.X),
            _ => 0
        };
        Drag(p);
        e.Handled = true;
    }

    private void Drag(Point p)
    {
        tentative = gesture == Gesture.Overview
            ? (int)Math.Round(length * Math.Clamp(p.X / Math.Max(1, ActualWidth), 0, 1)) : TimeAt(p.X);
        if (gesture is Gesture.Start or Gesture.End && selected != null)
            tentative = ClampBoundary(rows, selected.Index - 1, length, gesture == Gesture.Start, tentative + grabOffset);
        PaintCursor();
    }

    internal static int ClampBoundary(IReadOnlyList<ReviewRow> items, int i, int duration, bool start, int value)
    {
        var cue = items[i].Value;
        int lo = start ? (i == 0 ? 0 : items[i - 1].Value.End) : cue.Start + 1;
        int hi = start ? cue.End - 1 : (i + 1 == items.Count ? duration : items[i + 1].Value.Start);
        return Math.Clamp(value, lo, hi);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        var p = e.GetPosition(this);
        if (IsMouseCaptured) Drag(p);
        else Cursor = Hit(p) is Gesture.Start or Gesture.End ? Cursors.SizeWE : Cursors.Hand;
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        if (!IsMouseCaptured) return;
        Drag(e.GetPosition(this));
        var action = gesture;
        CancelGesture();
        if (action is Gesture.Start or Gesture.End)
            SetBoundary?.Invoke(action == Gesture.Start, tentative);
        else if (action != Gesture.None) Seek?.Invoke(tentative);
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        gesture = Gesture.None;
        PaintCursor();
        base.OnLostMouseCapture(e);
    }

    public void CancelGesture()
    {
        gesture = Gesture.None;
        if (IsMouseCaptured) ReleaseMouseCapture();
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

    private FormattedText Text(string value, Brush color, bool mono = true) =>
        new(value, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, mono ? Mono : Body,
            mono ? 11 : 12, color, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    private void PaintCursor()
    {
        using var dc = cursor.RenderOpen();
        double w = ActualWidth, h = ActualHeight;
        if (visible <= 0 || w < 12 || h < 26) return;
        int ms = gesture == Gesture.None ? position : tentative;
        double x = X(ms);
        dc.DrawLine(Playhead, new Point(x, 12), new Point(x, OverviewTop - 3));
        dc.DrawGeometry(Brushes.White, null, Pointer(x));
        dc.DrawRectangle(Brushes.White, null, new Rect(w * ms / length - 1, h - 11, 2, 10));
        if (gesture != Gesture.None)
        {
            var label = Text(Format.Clock(ms, true), Ink);
            double offset = Math.Clamp(x - label.Width / 2, 4, Math.Max(4, w - label.Width - 5));
            dc.DrawRoundedRectangle(Highlight, null, new Rect(offset - 4, 0, label.Width + 8, 17), 3, 3);
            dc.DrawText(label, new Point(offset, 1));
        }
        if (IsKeyboardFocused) dc.DrawRectangle(null, new Pen(Highlight, 1), new Rect(.5, .5, w - 1, h - 1));
    }

    private static Geometry Pointer(double x)
    {
        var shape = new StreamGeometry();
        using var pen = shape.Open();
        pen.BeginFigure(new Point(x - 4, 12), true, true);
        pen.LineTo(new Point(x + 4, 12), false, false);
        pen.LineTo(new Point(x + 4, 16), false, false);
        pen.LineTo(new Point(x, 20), false, false);
        pen.LineTo(new Point(x - 4, 16), false, false);
        return shape;
    }

    public void Redraw()
    {
        // Selection, viewport and editability often change in the same input event.
        if (redrawPending || !IsVisible) return;
        redrawPending = true;
        Dispatcher.InvokeAsync(Paint, DispatcherPriority.Render);
    }

    private void Paint()
    {
        redrawPending = false;
        using var dc = content.RenderOpen();
        PaintCursor();
        double w = ActualWidth, h = ActualHeight;
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(0, 0, w, h));
        if (w < 12 || h < 38 || visible <= 0) return;
        double step = new[] { 250, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000 }
            .FirstOrDefault(s => s * w / visible >= 95, 3600000);
        for (double t = Math.Floor(left / step) * step; t <= left + visible; t += step)
        {
            double x = X(t);
            var label = Text(Format.Clock((int)t, step < 1000), Label);
            if (x >= 0 && x + label.Width < w) dc.DrawText(label, new Point(x + 1, 0));
            for (int j = 0; j < 5; j++)
            {
                double tick = X(t + step * j / 5);
                dc.DrawLine(Hair, new Point(tick, j == 0 ? 14 : 17), new Point(tick, 20));
            }
        }
        double bottom = OverviewTop - 4;
        double band = h >= 81 ? 23 : 5;
        double mid = (20 + bottom - band) / 2;
        double a = selected == null ? -1 : X(selected.Value.Start), b = selected == null ? -1 : X(selected.Value.End);
        if (b > a) dc.DrawRectangle(Active, null, new Rect(a, 20, b - a, Math.Max(0, bottom - 20)));
        dc.DrawLine(Hair, new Point(0, mid), new Point(w, mid));
        var bars = new StreamGeometry();
        var chosen = new StreamGeometry();
        using (var all = bars.Open())
        using (var current = chosen.Open())
        {
            for (int x = 0; wave.Length > 0 && x < w; x += 3)
            {
                int first = Math.Clamp((int)(TimeAt(x) * (double)wave.Length / length), 0, wave.Length - 1);
                int last = Math.Clamp((int)(TimeAt(x + 3) * (double)wave.Length / length), first + 1, wave.Length);
                int sum = 0;
                for (int j = first; j < last; j++) sum += wave[j];
                double size = Math.Max(.7, (bottom - band - 22) * .5 * sum / (255.0 * (last - first)));
                var path = x >= a && x < b ? current : all;
                path.BeginFigure(new Point(x, mid - size), false, false);
                path.LineTo(new Point(x, mid + size), true, false);
            }
        }
        dc.DrawGeometry(null, new Pen(Wave, 1.8), bars);
        dc.DrawGeometry(null, new Pen(Highlight, 2), chosen);
        dc.DrawRoundedRectangle(Surface, null, new Rect(0, h - 10, w, 8), 3, 3);
        dc.DrawRoundedRectangle(Rule, null, new Rect(w * left / length, h - 10, Math.Max(3, w * visible / length), 8), 3, 3);
        foreach (var row in rows)
        {
            int start = row.Value.Start, end = row.Value.End;
            var color = row == selected ? Highlight : row.Dirty ? Pending : row.NeedsReview ? Risk : Neutral;
            if (color != Neutral)
                dc.DrawRectangle(color, null, new Rect(w * start / length, h - 9, Math.Max(2, w * (end - start) / length), 6));
            double x = Math.Max(0, X(start)), right = Math.Min(w, X(end));
            if (right <= x) continue;
            double width = Math.Max(1, right - x - 2);
            dc.DrawRoundedRectangle(color, null, new Rect(x, bottom - band, width, band), 3, 3);
            if (band > 5 && width >= 36)
            {
                var label = Text(width < 80 ? row.Number : $"{row.Index}  {row.Chinese}",
                    color == Neutral ? Label : Ink, false);
                label.MaxTextWidth = width - 10;
                label.MaxLineCount = 1;
                label.Trimming = TextTrimming.CharacterEllipsis;
                dc.DrawText(label, new Point(x + 5, bottom - band + 3));
            }
        }
        if (CanEdit && b - a >= 16)
            foreach (double x in new[] { a, b })
                if (x >= 0 && x <= w)
                {
                    dc.DrawRoundedRectangle(Highlight, null, new Rect(x - 2, 20, 4, bottom - 20), 2, 2);
                    dc.DrawRoundedRectangle(Highlight, null, new Rect(x - 4, mid - 6, 8, 12), 3, 3);
                    dc.DrawRectangle(Ink, null, new Rect(x - 1, mid - 3, 2, 6));
                }
    }
}
