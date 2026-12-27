using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// The text renderer, waveform and WPF controls use the same opaque sRGB colors.
internal static class Palette
{
    private static readonly (string Key, uint Dark, uint Light)[] Colors =
    [
        ("Background", 0x101113, 0xF3F4F6),
        ("Panel", 0x1A1B1F, 0xFFFFFF),
        ("Rail", 0x101113, 0xF0F1F3),
        ("Raised", 0x292A2E, 0xF0F0F3),
        ("Hover", 0x2B2D31, 0xEAECF0),
        ("Divider", 0x2A2B31, 0xE9EAF0),
        ("Edge", 0x393A3F, 0xDADCE1),
        ("Text", 0xEEEEF1, 0x1B1D25),
        ("Sub", 0xB7BBC5, 0x484C58),
        ("Muted", 0xA0A3AE, 0x646670),
        ("Accent", 0xB0BCFF, 0x424FBC),
        ("Selection", 0x282C40, 0xEEF1FF),
        ("Brand", 0x5653C9, 0x504DBF),
        ("ActiveLine", 0x95A4FF, 0x535DD2),
        ("Success", 0x61D6AA, 0x077555),
        ("Amber", 0xF1BA73, 0x925007),
        ("Caution", 0x322A20, 0xFFF5E4),
        ("Info", 0x91BBFA, 0x2E5DAD),
        ("Coral", 0xFFA1A1, 0xB53041),
        ("Field", 0x242529, 0xF5F6F8),
        ("Wave", 0x7D8499, 0x798199),
        ("Clip", 0x25282F, 0xE3E5ED),
        ("Playhead", 0xFFA08D, 0xD3462C),
        ("Key", 0x33353B, 0xE7E9EF),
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
