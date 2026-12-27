using System.Globalization;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace LectureDub;

/// <summary>Local time scale over an absolute overview. Dragging is provisional up to release.</summary>
internal sealed class Timeline : FrameworkElement
{
    private Brush Ink(string key) => (Brush)FindResource(key);
    private static readonly Geometry Needle = Geometry.Parse("M-4.5 0H4.5V4L0 9L-4.5 4Z");
    private readonly Typeface clockFace = App.Face("Mono");
    private readonly DrawingVisual cursor = new();
    private int length, position;
    private double left, visible;
    private byte[] wave = [];
    private IReadOnlyList<ReviewRow> rows = [];
    private ReviewRow? selected;
    private enum Gesture { None, Seek, Overview, Start, End }
    private Gesture gesture;
    private int tentative, grabOffset;
    private Point? hover;

    public Timeline()
    {
        AddVisualChild(cursor);
        ClipToBounds = true;
        Focusable = true;
        Cursor = Cursors.Hand;
        IsKeyboardFocusedChanged += (_, _) => PaintCursor();
    }

    protected override int VisualChildrenCount => 1;
    protected override Visual GetVisualChild(int index) =>
        index == 0 ? cursor : throw new ArgumentOutOfRangeException(nameof(index));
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
            InvalidateVisual();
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
        InvalidateVisual();
    }

    public void Select(ReviewRow? row)
    {
        selected = row;
        if (row != null && visible < length && (row.Value.Start < left || row.Value.End > left + visible))
            left = Math.Clamp(row.Value.Start - visible * .28, 0, length - visible);
        InvalidateVisual();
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

    private int PointerTime(Point p, Gesture action) => action == Gesture.Overview
        ? (int)Math.Round(length * Math.Clamp(p.X / Math.Max(1, ActualWidth), 0, 1)) : TimeAt(p.X);

    private void Drag(Point p)
    {
        tentative = PointerTime(p, gesture);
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
        hover = p;
        if (IsMouseCaptured) Drag(p);
        else
        {
            Cursor = Hit(p) is Gesture.Start or Gesture.End ? Cursors.SizeWE : Cursors.Hand;
            PaintCursor();
        }
    }

    protected override void OnMouseLeave(MouseEventArgs e)
    {
        hover = null;
        PaintCursor();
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

    protected override void OnDpiChanged(DpiScale oldDpi, DpiScale newDpi) => InvalidateVisual();

    private double Align(double x)
    {
        double scale = VisualTreeHelper.GetDpi(this).DpiScaleX;
        return Math.Round(x * scale) / scale;
    }

    private FormattedText Text(string value, Brush color, bool mono = true) =>
        new(value, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, mono ? clockFace : App.Body,
            mono ? 12 : 13, color, VisualTreeHelper.GetDpi(this).PixelsPerDip);

    private void PaintCursor()
    {
        using var dc = cursor.RenderOpen();
        double w = ActualWidth, h = ActualHeight;
        if (visible <= 0 || w < 12 || h < 26) return;
        int ms = gesture == Gesture.None ? position : tentative;
        double x = Align(X(ms));
        var head = Ink("Playhead");
        dc.PushTransform(new TranslateTransform(x, 12));
        var start = new Point(0, 4);
        var end = new Point(0, OverviewTop - 14);
        dc.DrawLine(new Pen(Ink("Rail"), 3), start, end);
        dc.DrawLine(new Pen(head, 1.5), start, end);
        dc.DrawGeometry(head, null, Needle);
        dc.Pop();
        dc.DrawRectangle(head, null, new Rect(w * ms / length - 1, h - 11, 2, 10));
        if (gesture != Gesture.None || hover.HasValue)
        {
            var p = hover.GetValueOrDefault();
            var action = gesture == Gesture.None ? Hit(p) : gesture;
            bool preview = gesture == Gesture.None;
            if (preview)
                ms = action switch
                {
                    Gesture.Start => selected!.Value.Start,
                    Gesture.End => selected!.Value.End,
                    _ => PointerTime(p, action)
                };
            double at = action == Gesture.Overview ? w * ms / length : Align(X(ms));
            if (preview && action != Gesture.Overview)
                dc.DrawLine(new Pen(Ink("Muted"), 1), new Point(at, 18), new Point(at, OverviewTop - 3));
            var label = Text(Format.Clock(ms, true), preview ? Ink("Text") : Brushes.White);
            double offset = Align(Math.Clamp(at - label.Width / 2, 6, Math.Max(6, w - label.Width - 6)));
            dc.DrawRoundedRectangle(Ink(preview ? "Raised" : "Brand"), null,
                new Rect(offset - 6, 0, label.Width + 12, 18), 4, 4);
            dc.DrawText(label, new Point(offset, 1));
        }
        if (IsKeyboardFocused) dc.DrawRectangle(null, new Pen(Ink("Focus"), 1), new Rect(.5, .5, w - 1, h - 1));
    }

    // WPF coalesces selection, layout and zoom changes into its next render pass.
    // A playback tick still updates only the lightweight cursor.
    protected override void OnRender(DrawingContext dc)
    {
        PaintCursor();
        double w = ActualWidth, h = ActualHeight;
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(0, 0, w, h));
        if (w < 12 || h < 38 || visible <= 0) return;
        var hair = new Pen(Ink("Edge"), 1);
        var labelInk = Ink("Muted");
        var selectedInk = Ink("ActiveLine");
        double step = new[] { 250, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000 }
            .FirstOrDefault(s => s * w / visible >= 95, 3600000);
        for (double t = Math.Floor(left / step) * step; t <= left + visible; t += step)
        {
            double x = X(t);
            var label = Text(Format.Clock((int)t, step < 1000), labelInk);
            if (x >= 0 && x + label.Width < w) dc.DrawText(label, new Point(Align(x + 1), 0));
            for (int j = 0; j < 5; j++)
            {
                double tick = X(t + step * j / 5);
                dc.DrawLine(hair, new Point(tick, j == 0 ? 14 : 17), new Point(tick, 20));
            }
        }
        double bottom = OverviewTop - 4;
        double band = h >= 81 ? 25 : 5;
        double mid = (20 + bottom - band) / 2;
        double a = selected == null ? -1 : X(selected.Value.Start), b = selected == null ? -1 : X(selected.Value.End);
        if (b > a) dc.DrawRectangle(Ink("Selection"), null, new Rect(a, 20, b - a, Math.Max(0, bottom - 20)));
        dc.DrawLine(hair, new Point(0, mid), new Point(w, mid));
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
        dc.DrawGeometry(null, new Pen(Ink("Wave"), 1.8) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, bars);
        dc.DrawGeometry(null, new Pen(selectedInk, 2) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, chosen);
        var clip = Ink("Clip");
        var cueText = Ink("Sub");
        var risk = Ink("Amber");
        var pending = Ink("Info");
        var brand = Ink("Brand");
        dc.DrawRoundedRectangle(Ink("Raised"), null, new Rect(0, h - 9, w, 6), 3, 3);
        dc.DrawRoundedRectangle(Ink("Wave"), null, new Rect(w * left / length, h - 10, Math.Max(4, w * visible / length), 8), 3, 3);
        foreach (var row in rows)
        {
            int start = row.Value.Start, end = row.Value.End;
            Brush? mark = row.Dirty ? pending : row.NeedsReview ? risk : null;
            if (row == selected || mark != null)
                dc.DrawRectangle(row == selected ? selectedInk : mark, null,
                    new Rect(w * start / length, h - 10, Math.Max(2, w * (end - start) / length), 8));

            double x = Math.Max(0, X(start)), right = Math.Min(w, X(end));
            if (right <= x) continue;
            double width = Math.Max(1, right - x - 3);
            var background = row == selected ? brand : band <= 5 && mark != null ? mark : clip;
            dc.DrawRoundedRectangle(background, null, new Rect(x, bottom - band, width, band), 4, 4);
            if (band <= 5) continue;
            double inset = 7;
            if (mark != null && row != selected && width > 15)
            {
                dc.DrawEllipse(mark, null, new Point(x + 8, bottom - band / 2), 2.5, 2.5);
                inset += 8;
            }
            if (width < inset + 28) continue;
            var label = Text(width < 80 ? row.Number : $"{row.Index}   {row.Chinese}",
                row == selected ? Brushes.White : cueText, false);
            label.MaxTextWidth = width - inset - 5;
            label.MaxLineCount = 1;
            label.Trimming = TextTrimming.CharacterEllipsis;
            label.LineHeight = 18;
            dc.DrawText(label, new Point(Align(x + inset), Align(bottom - band + (band - label.LineHeight) / 2)));
        }
        if (CanEdit && b - a >= 16)
            foreach (double x in new[] { a, b })
                if (x >= 0 && x <= w)
                {
                    dc.DrawRoundedRectangle(selectedInk, null, new Rect(Align(x) - 1, 20, 2, bottom - 20), 2, 2);
                    dc.DrawRoundedRectangle(selectedInk, null, new Rect(Align(x) - 4, mid - 8, 8, 16), 3, 3);
                    dc.DrawRectangle(Ink("Panel"), null, new Rect(Align(x) - 1, mid - 4, 2, 8));
                }
    }
}
