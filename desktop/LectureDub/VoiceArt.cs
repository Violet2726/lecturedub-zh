using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// Two line families cross at the same time origin. Static drawing, no idle timer.
internal sealed class VoiceArt : FrameworkElement
{
    protected override void OnRender(DrawingContext dc)
    {
        double width = ActualWidth, height = ActualHeight;
        if (width <= 0 || height <= 0) return;
        var ink = new LinearGradientBrush
        {
            StartPoint = new Point(0, .5),
            EndPoint = new Point(1, .5),
            GradientStops =
            {
                new(Color.FromArgb(0, 81, 140, 250), 0),
                new(Color.FromRgb(94, 155, 255), .23),
                new(Color.FromRgb(128, 98, 255), .48),
                new(Color.FromRgb(178, 104, 250), .68),
                new(Color.FromRgb(238, 141, 155), .81),
                new(Color.FromArgb(0, 229, 126, 194), 1)
            }
        };
        ink.Freeze();
        for (int i = 0; i < 24; i++)
        {
            var path = new StreamGeometry();
            double phase = i / 23d;
            using (var g = path.Open())
            {
                for (int step = 0; step <= 300; step++)
                {
                    double x = step / 300d, u = x - .5;
                    double amp = Math.Exp(-16 * u * u);
                    double wave = .66 * Math.Sin(17 * u - 2.1 * phase) + .34 * Math.Sin(39 * u + 3.4 * phase);
                    double mix = Math.Cos(9 * u) * (.5 - phase);
                    var point = new Point(width * x, height * (.5 + .46 * amp * (wave + .47 * mix)));
                    if (step == 0) g.BeginFigure(point, false, false);
                    else g.LineTo(point, true, true);
                }
            }
            dc.PushOpacity(.38 + .55 * Math.Pow(Math.Abs(2 * phase - 1), 2));
            dc.DrawGeometry(null, new Pen(ink, 1.15), path);
            dc.Pop();
        }
    }
}
