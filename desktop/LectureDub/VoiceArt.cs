using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// A static pair of waveforms around the same mark used in the title bar.
internal sealed class VoiceArt : FrameworkElement
{
    protected override void OnRender(DrawingContext dc)
    {
        double w = ActualWidth, h = ActualHeight;
        if (w < 90 || h < 20) return;
        double side = Math.Min(w * .14, h * .56);
        double middle = w / 2, baseline = h / 2;
        var mark = (ImageSource)FindResource("Wordmark");
        dc.DrawImage(mark, new Rect(middle - side / 2, baseline - side / 2, side, side));
        double span = middle - side * .84;
        double step = Math.Clamp(w / 120, 3.2, 5);
        int count = (int)(span / step);
        for (int channel = 0; channel <= 1; channel++)
        {
            var color = channel == 0 ? Color.FromRgb(110, 133, 237) : Color.FromRgb(134, 103, 241);
            var ink = new LinearGradientBrush
            {
                StartPoint = new Point(channel, .5), EndPoint = new Point(1 - channel, .5),
                GradientStops =
                {
                    new(Color.FromArgb(0, color.R, color.G, color.B), 0),
                    new(Color.FromArgb(150, color.R, color.G, color.B), .4),
                    new(color, 1)
                }
            };
            var bars = new StreamGeometry();
            using (var g = bars.Open())
            {
                for (int i = 0; i <= count; i++)
                {
                    double t = (double)i / count, x = step * i;
                    if (channel == 1) x = w - x;
                    double envelope = Math.Pow(Math.Sin(Math.PI * t), .8);
                    double pulse = .54 + .24 * Math.Cos(t * 19 - channel * 3) + .22 * Math.Sin(t * 34 + channel);
                    double level = .62 + .38 * Math.Sin(i * 2.21 + Math.Sin(i + channel) * 5);
                    double amplitude = h * (.006 + .47 * envelope * pulse * level);
                    g.BeginFigure(new Point(x, baseline - amplitude), false, false);
                    g.LineTo(new Point(x, baseline + amplitude), true, false);
                }
            }
            dc.DrawGeometry(null, new Pen(ink, step * .59) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, bars);
        }
    }
}
