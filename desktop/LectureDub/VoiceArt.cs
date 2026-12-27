using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// Two voices on one clock. Draw once at the size of the empty workspace.
internal sealed class VoiceArt : FrameworkElement
{
    protected override void OnRender(DrawingContext dc)
    {
        double w = ActualWidth, h = ActualHeight;
        if (w < 90 || h < 20 || SystemParameters.HighContrast) return;
        double axis = Math.Round(w * .48);
        var guide = (Brush)FindResource("Edge");
        var ruler = new Pen(guide, .85);
        double gap = Math.Max(7, w / 50);
        for (int i = -24; i <= 24; i++)
        {
            double x = axis + i * gap;
            if (x < 0 || x > w) continue;
            double tick = i % 4 == 0 ? 7 : 3;
            dc.DrawLine(ruler, new Point(x, h * .5 - tick / 2), new Point(x, h * .5 + tick / 2));
        }
        foreach (int voice in new[] { -1, 1 })
        {
            var ink = (SolidColorBrush)FindResource(voice < 0 ? "ActiveLine" : "Signal");
            var wash = new LinearGradientBrush();
            wash.StartPoint = new Point(0, .5);
            wash.EndPoint = new Point(1, .5);
            Color edge = ink.Color with { A = 0 };
            wash.GradientStops.Add(new GradientStop(edge, 0));
            wash.GradientStops.Add(new GradientStop(ink.Color, .32));
            wash.GradientStops.Add(new GradientStop(ink.Color, .7));
            wash.GradientStops.Add(new GradientStop(edge, 1));
            double y = h * (voice < 0 ? .267 : .734);
            double step = w / Math.Floor(w / (h > 135 ? 4.6 : 3.5));
            var lines = new StreamGeometry();
            using (var path = lines.Open())
            {
                for (double x = 0; x <= w; x += step)
                {
                    double t = x / w;
                    double Pulse(double center, double width) => Math.Exp(-Math.Pow((t - center) / width, 2));
                    double envelope = voice < 0
                        ? .46 * Pulse(.19, .05) + Pulse(.33, .055) + .55 * Pulse(.43, .045) +
                            .66 * Pulse(.61, .05) + .45 * Pulse(.71, .042) + .36 * Pulse(.83, .024)
                        : .32 * Pulse(.15, .054) + .47 * Pulse(.25, .045) + .66 * Pulse(.38, .055) +
                            .81 * Pulse(.58, .06) + Pulse(.69, .045) + .51 * Pulse(.82, .053);
                    double level = .64 + .36 * Math.Cos(117 * t + Math.Sin(227 * t + voice) * 2);
                    double amplitude = h * (.006 + .208 * envelope * level);
                    path.BeginFigure(new Point(x, y - amplitude), false, false);
                    path.LineTo(new Point(x, y + amplitude), true, false);
                }
            }
            dc.DrawGeometry(null, new Pen(wash, step * .58)
                { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, lines);
        }
        double side = Math.Min(44, h * .26);
        var center = new Point(axis, h / 2);
        dc.DrawLine(new Pen(guide, 1), new Point(axis, h * .06), new Point(axis, h * .94));
        dc.DrawEllipse((Brush)FindResource("Panel"), null, center, side * .76, side * .76);
        dc.DrawImage((ImageSource)FindResource("Wordmark"), new Rect(axis - side / 2, center.Y - side / 2, side, side));
    }
}
