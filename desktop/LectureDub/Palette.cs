using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// The text renderer, waveform and WPF controls use the same opaque sRGB colors.
internal static class Palette
{
    private static readonly (string Key, uint Dark, uint Light)[] Colors =
    [
        ("Background", 0x121215, 0xF7F7F9),
        ("Panel", 0x19191D, 0xFFFFFF),
        ("Rail", 0x141417, 0xF6F6F9),
        ("Raised", 0x242429, 0xF0F0F4),
        ("Hover", 0x2C2C33, 0xEAEAF0),
        ("Divider", 0x2C2C32, 0xE5E5EB),
        ("Edge", 0x3C3C46, 0xD6D6DE),
        ("Text", 0xF1F1F5, 0x1B1B25),
        ("Sub", 0xC4C4CE, 0x444454),
        ("Muted", 0xA0A0AD, 0x666677),
        ("Accent", 0xB0A8FF, 0x5841D1),
        ("AccentDark", 0x29263E, 0xEFEEFF),
        ("Brand", 0x6954E0, 0x6045DA),
        ("ActiveLine", 0x988BFF, 0x6853E0),
        ("Success", 0x67D8AE, 0x147454),
        ("Amber", 0xF0B66B, 0x975208),
        ("Caution", 0x31291F, 0xFFF4E1),
        ("Violet", 0x88BDFF, 0x255FBA),
        ("Coral", 0xFF9A9D, 0xB92F46),
        ("Field", 0x202025, 0xFAFAFC),
        ("Wave", 0x8485A7, 0x8586AB),
        ("Clip", 0x30303A, 0xE6E7F1),
        ("Playhead", 0xFF9688, 0xDE453C),
        ("Key", 0x35353E, 0xEBEBF1),
        ("Match", 0x554322, 0xFAE393),
        ("MatchInk", 0xFFF0BE, 0x372609),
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
