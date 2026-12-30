using System.Globalization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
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

    protected override AutomationPeer OnCreateAutomationPeer() => new TimelinePeer(this);

    // The screen reader follows the same absolute millisecond clock as the seek bar.
    private sealed class TimelinePeer(Timeline owner) : FrameworkElementAutomationPeer(owner), IRangeValueProvider
    {
        protected override string GetClassNameCore() => nameof(Timeline);
        protected override AutomationControlType GetAutomationControlTypeCore() => AutomationControlType.Slider;
        public override object? GetPattern(PatternInterface pattern) =>
            pattern == PatternInterface.RangeValue ? this : base.GetPattern(pattern);

        public bool IsReadOnly => owner.length == 0;
        public double Minimum => 0;
        public double Maximum => owner.length;
        public double Value => owner.position;
        public double SmallChange => 100;
        public double LargeChange => 1000;
        public void SetValue(double value)
        {
            if (!IsEnabled()) throw new ElementNotEnabledException();
            if (IsReadOnly) throw new InvalidOperationException();
            if (!double.IsFinite(value) || value < Minimum || value > Maximum)
                throw new ArgumentOutOfRangeException(nameof(value));
            owner.Seek?.Invoke((int)Math.Round(value));
        }
    }

    protected override int VisualChildrenCount => 1;
    protected override Visual GetVisualChild(int index) =>
        index == 0 ? cursor : throw new ArgumentOutOfRangeException(nameof(index));
    public event Action<int>? Seek;
    public event Action<int?>? ZoomChanged;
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
    private const double WaveTop = 25;
    private double ClipHeight => ActualHeight >= 114 ? 28 : ActualHeight >= 94 ? 21 : 5;
    private double ClipBottom => OverviewTop - (ActualHeight < 114 ? 6 : 12);
    private double WaveBottom => ClipBottom - ClipHeight - 6;
    // Start with enough width to read an ordinary phrase and enough context
    // to locate the neighbouring ones. Once the user zooms, keep their scale.
    private double DefaultSpan => Math.Min(length, Math.Clamp(ActualWidth / 44 * 1000, 9000, 36000));
    private bool initialScale;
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
        initialScale = true;
        Window(DefaultSpan, 0);
    }

    protected override void OnRenderSizeChanged(SizeChangedInfo info)
    {
        base.OnRenderSizeChanged(info);
        if (initialScale && info.WidthChanged && length > 0)
            Window(DefaultSpan, position - DefaultSpan * .42);
    }

    private void Window(double span, double origin)
    {
        visible = Math.Clamp(span, Math.Min(2000, length), length);
        left = Math.Clamp(origin, 0, length - visible);
        ZoomChanged?.Invoke(visible >= length ? null : (int)Math.Round(visible));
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
        int previous = position;
        position = Math.Clamp(ms, 0, length);
        if (position != previous && UIElementAutomationPeer.FromElement(this) is TimelinePeer peer)
            peer.RaisePropertyChangedEvent(RangeValuePatternIdentifiers.ValueProperty, (double)previous, (double)position);
        if (position < left || position > left + visible)
            Window(visible, position - visible * .28);
        else PaintCursor();
    }

    public void FocusSelection()
    {
        initialScale = false;
        if (selected == null) { Window(DefaultSpan, position - DefaultSpan * .35); return; }
        var cue = selected.Value;
        double span = Math.Max(5000, (cue.End - cue.Start) * 2.4);
        Window(span, (cue.Start + (double)cue.End - span) / 2);
    }

    public void Zoom(double factor, double? at = null)
    {
        if (length == 0 || factor <= 0) return;
        initialScale = false;
        double pivot = at ?? Math.Clamp(position, left, left + visible);
        double span = Math.Clamp(visible / factor, Math.Min(2000, length), length);
        Window(span, pivot - (pivot - left) * span / visible);
    }

    protected override void OnMouseWheel(MouseWheelEventArgs e)
    {
        if (IsMouseCaptured || length == 0) return;
        initialScale = false;
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
            Window(visible, left - Math.Sign(e.Delta) * visible * .24);
        else Zoom(e.Delta > 0 ? 1.5 : 1 / 1.5, TimeAt(e.GetPosition(this).X));
        e.Handled = true;
    }

    private Gesture Hit(Point p)
    {
        if (p.Y >= OverviewTop) return Gesture.Overview;
        if (!CanEdit || selected == null || p.Y < WaveTop || p.Y > WaveBottom || visible == 0) return Gesture.Seek;
        double a = X(selected.Value.Start), b = X(selected.Value.End);
        if (b - a < 20) return Gesture.Seek;
        if (a >= 0 && p.X - a is >= -4 and < 10) return Gesture.Start;
        if (b <= ActualWidth && b - p.X is >= -4 and < 10) return Gesture.End;
        return Gesture.Seek;
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        if (length <= 0) return;
        Focus();
        var p = e.GetPosition(this);
        gesture = Hit(p);
        if (!CaptureMouse()) { gesture = Gesture.None; return; }
        initialScale = false;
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
            Seek?.Invoke((int)Math.Clamp((long)position + (e.Key == Key.Left ? -1 : 1) *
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

    private void DrawLabel(DrawingContext dc, FormattedText label, double x, double y) =>
        dc.DrawText(label, new Point(Align(x), Align(y + label.Baseline) - label.Baseline));

    private void PaintCursor()
    {
        using var dc = cursor.RenderOpen();
        double w = ActualWidth, h = ActualHeight;
        if (visible <= 0 || w < 12 || h < 72) return;
        int ms = gesture == Gesture.None ? position : tentative;
        double x = Align(X(ms));
        var head = Ink("Playhead");
        dc.PushTransform(new TranslateTransform(x, 16));
        var start = new Point(0, 4);
        // Stop above the captions so the playhead never strikes through a number or glyph.
        var end = new Point(0, (ClipHeight > 5 ? WaveBottom + 5 : ClipBottom) - 16);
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
            if (preview && action == Gesture.Seek)
                dc.DrawLine(new Pen(Ink("Muted"), 1), new Point(at, 18), new Point(at, OverviewTop - 3));
            string prefix = action == Gesture.Start ? "入点  " : action == Gesture.End ? "出点  " : "";
            var label = Text(prefix + Format.Clock(ms, true), preview ? Ink("Text") : Ink("OnBrand"));
            double offset = Align(Math.Clamp(at - label.Width / 2, 6, Math.Max(6, w - label.Width - 6)));
            dc.DrawRoundedRectangle(Ink(preview ? "Raised" : "Brand"), null,
                new Rect(offset - 6, 0, label.Width + 12, 21), 5, 5);
            DrawLabel(dc, label, offset, 3);
        }
        if (IsKeyboardFocused) dc.DrawRectangle(null, new Pen(Ink("Focus"), 1), new Rect(.5, .5, w - 1, h - 1));
    }

    // Anchor bins to the recording. Scrolling at a fixed zoom must translate
    // the waveform without regrouping samples or changing its silhouette.
    private StreamGeometry Envelope(double mid, double height)
    {
        double period = (double)length / wave.Length;
        double pixels = ActualWidth * VisualTreeHelper.GetDpi(this).DpiScaleX;
        int stride = Math.Max(1, (int)Math.Round(visible / period / pixels));
        double bin = stride * period;
        int first = Math.Max(0, (int)(left / bin) - 1);
        int end = Math.Min((wave.Length - 1) / stride + 1, (int)Math.Ceiling((left + visible) / bin) + 1);
        var levels = new double[end - first];
        for (int i = first; i < end; i++)
        {
            int start = i * stride, stop = Math.Min(start + stride, wave.Length);
            int sum = 0;
            for (int j = start; j < stop; j++) sum += wave[j];
            levels[i - first] = Math.Max(.45, height * sum / (255 * (stop - start)));
        }
        double x = X((first + .5) * bin), step = ActualWidth * bin / visible;
        var shape = new StreamGeometry();
        using var path = shape.Open();
        path.BeginFigure(new Point(x - step / 2, mid - levels[0]), true, true);
        for (int i = 0; i < levels.Length; i++)
            path.LineTo(new Point(x + i * step, mid - levels[i]), false, false);
        double right = x + (levels.Length - .5) * step;
        path.LineTo(new Point(right, mid - levels[^1]), false, false);
        path.LineTo(new Point(right, mid + levels[^1]), false, false);
        for (int i = levels.Length - 1; i >= 0; i--)
            path.LineTo(new Point(x + i * step, mid + levels[i]), false, false);
        path.LineTo(new Point(x - step / 2, mid + levels[0]), false, false);
        return shape;
    }

    // WPF coalesces selection, layout and zoom changes into its next render pass.
    // A playback tick still updates only the lightweight cursor.
    protected override void OnRender(DrawingContext dc)
    {
        PaintCursor();
        double w = ActualWidth, h = ActualHeight;
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(0, 0, w, h));
        if (w < 12 || h < 72 || visible <= 0) return;
        var hair = new Pen(Ink("Edge"), 1);
        var guide = new Pen(Ink("Divider"), .75);
        var labelInk = Ink("Muted");
        var selectedInk = Ink("Signal");
        double step = new[] { 250, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000 }
            .FirstOrDefault(s => s * w / visible >= (s < 1000 ? 97 : 74), 3600000);
        for (double t = Math.Floor(left / step) * step; t <= left + visible; t += step)
        {
            double x = X(t);
            var label = Text(Format.Clock((int)t, step < 1000), labelInk);
            dc.DrawLine(guide, new Point(Align(x), WaveTop), new Point(Align(x), WaveBottom));
            if (x >= 0 && x + label.Width / 2 < w)
                DrawLabel(dc, label, Math.Max(0, x - label.Width / 2), 0);
            for (int j = 0; j < 10; j++)
            {
                double tick = Align(X(t + step * j / 10));
                dc.DrawLine(j == 0 ? new Pen(labelInk, 1) : hair,
                    new Point(tick, j == 0 ? 17 : j == 5 ? 19 : 21), new Point(tick, 23));
            }
        }
        double bottom = ClipBottom;
        double band = ClipHeight;
        double waveHeight = WaveBottom - WaveTop;
        double mid = (WaveTop + WaveBottom) / 2;
        double a = selected == null ? -1 : X(selected.Value.Start), b = selected == null ? -1 : X(selected.Value.End);
        if (b > a) dc.DrawRoundedRectangle(Ink("SignalBed"), null,
            new Rect(a, WaveTop, b - a, waveHeight), 3, 3);
        dc.DrawLine(hair, new Point(0, mid), new Point(w, mid));
        if (wave.Length > 0)
        {
            var shape = Envelope(mid, waveHeight / 2 - 2);
            dc.DrawGeometry(Ink("Wave"), null, shape);
            if (b > a)
            {
                dc.PushClip(new RectangleGeometry(new Rect(a, WaveTop, b - a, waveHeight)));
                dc.DrawGeometry(Ink("ActiveWave"), null, shape);
                dc.Pop();
            }
        }
        var clip = Ink("Clip");
        var cueText = Ink("Sub");
        var risk = Ink("Amber");
        double digit = Text("0", labelInk).Width;
        var pending = Ink("Info");
        var selectedClip = Ink("Selection");
        var selectionEdge = new Pen(Ink("ActiveLine"), 1);
        dc.DrawRoundedRectangle(Ink("Raised"), null, new Rect(0, h - 8, w, 5), 3, 3);
        dc.DrawRoundedRectangle(Ink("InputEdge"), null, new Rect(w * left / length, h - 9, Math.Max(4, w * visible / length), 7), 3, 3);
        foreach (var row in rows)
        {
            int start = row.Value.Start, end = row.Value.End;
            Brush? mark = row.Dirty ? pending : row.NeedsReview ? risk : null;
            if (row == selected || mark != null)
                dc.DrawRectangle(row == selected ? Ink("ActiveLine") : mark, null,
                    new Rect(w * start / length, h - 9, Math.Max(2, w * (end - start) / length), 7));

            double x = Math.Max(0, X(start)), right = Math.Min(w, X(end));
            if (right <= x) continue;
            double width = Math.Max(1, right - x - 3);
            var background = row == selected ? selectedClip : band <= 5 && mark != null ? mark : clip;
            dc.DrawRoundedRectangle(background, row == selected ? selectionEdge : null,
                new Rect(x, bottom - band, width, band), 3, 3);
            if (band <= 5) continue;
            double inset = 7;
            if (mark != null && row != selected && width > 15)
            {
                dc.DrawEllipse(mark, null, new Point(x + 8, bottom - band / 2), 2.5, 2.5);
                inset += 8;
            }
            if (width < inset + digit * row.Number.Length + 6) continue;
            bool compact = width < 110 || string.IsNullOrWhiteSpace(row.Chinese);
            var label = Text(compact ? row.Number : $"{row.Number}   {row.Chinese}",
                row == selected ? Ink("Accent") : cueText, compact);
            if (!compact)
            {
                label.SetFontTypeface(clockFace, 0, row.Number.Length);
                label.SetFontSize(12, 0, row.Number.Length);
                if (row != selected) label.SetForegroundBrush(labelInk, 0, row.Number.Length);
            }
            label.MaxTextWidth = width - inset - 5;
            label.MaxLineCount = 1;
            label.Trimming = TextTrimming.CharacterEllipsis;
            label.LineHeight = 18;
            DrawLabel(dc, label, x + inset, bottom - band + (band - label.LineHeight) / 2);
        }
        if (CanEdit && b - a >= 20)
        {
            DrawHandle(a, true);
            DrawHandle(b, false);
        }

        void DrawHandle(double x, bool start)
        {
            if (x < 0 || x > w) return;
            double edge = Align(x);
            double extent = Math.Min(12, waveHeight / 2);
            double grip = edge + (start ? 4.5 : -4.5);
            dc.DrawRoundedRectangle(selectedInk, null, new Rect(edge - .8, WaveTop, 1.6, waveHeight), 1, 1);
            dc.DrawRoundedRectangle(selectedInk, new Pen(Ink("SignalBed"), 1.5),
                new Rect(grip - 4, mid - extent, 8, 2 * extent), 3, 3);
            dc.DrawRoundedRectangle(Ink("SignalBed"), null, new Rect(grip - .8, mid - extent * .45, 1.6, extent * .9), 1, 1);
        }
    }
}
