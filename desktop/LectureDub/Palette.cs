using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// The text renderer, waveform and WPF controls use the same opaque sRGB colors.
internal static class Palette
{
    private static readonly (string Key, uint Dark, uint Light)[] Colors =
    [
        ("Background", 0x101116, 0xF4F5F9),
        ("Panel", 0x191B22, 0xFFFFFF),
        ("Rail", 0x101116, 0xF1F3F8),
        ("Raised", 0x272A34, 0xE9ECF3),
        ("Hover", 0x242833, 0xE7EAF2),
        ("Divider", 0x2A2D38, 0xE5E8F1),
        ("Edge", 0x414654, 0xCDD2DE),
        ("Field", 0x21242D, 0xF5F7FB),
        ("InputEdge", 0x707A92, 0x848CA0),
        ("Text", 0xF0F1F6, 0x181B26),
        ("Sub", 0xC4C9D6, 0x3F4759),
        ("Muted", 0xA9B0C0, 0x575F72),
        ("Disabled", 0x80879A, 0x747C90),
        ("Accent", 0xBBB7FF, 0x4D3DB4),
        ("Selection", 0x2B2C45, 0xEFEEFF),
        ("Brand", 0x6351D3, 0x5945CB),
        ("Focus", 0xC6C4FF, 0x5142C2),
        ("ActiveLine", 0xA7A7FF, 0x6052D6),
        ("Success", 0x67D6B3, 0x056C51),
        ("Amber", 0xF2C07B, 0x8B4B06),
        ("Caution", 0x352B23, 0xFFF4E1),
        ("Info", 0x95C1FF, 0x2D56A1),
        ("Coral", 0xFFAAAA, 0xAF2A43),
        ("Wave", 0x7D869F, 0x737D98),
        ("Clip", 0x252936, 0xE3E7F2),
        ("Playhead", 0xFFAC91, 0xC43C29),
        ("Key", 0x323643, 0xE6E9F2),
        ("Match", 0x51401F, 0xFDE492),
    ];

    public static bool IsLight { get; private set; }

    public static void Apply(bool light)
    {
        var resources = Application.Current.Resources;
        if (IsLight == light && resources.Contains("Panel")) return;
        IsLight = light;
        foreach (var (key, dark, bright) in Colors)
        {
            uint rgb = light ? bright : dark;
            var brush = new SolidColorBrush(Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb));
            brush.Freeze();
            resources[key] = brush;
        }
    }
}
