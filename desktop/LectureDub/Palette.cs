using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// The text renderer, waveform and WPF controls use the same opaque sRGB colors.
internal static class Palette
{
    private static readonly (string Key, uint Dark, uint Light)[] Colors =
    [
        ("Background", 0x111216, 0xF1F2F5),
        ("Panel", 0x181A1F, 0xFDFDFE),
        ("Rail", 0x111317, 0xF1F3F6),
        ("Raised", 0x2A2D35, 0xE5E9EF),
        ("Hover", 0x20232A, 0xF1F4F9),
        ("Divider", 0x303237, 0xE3E5EA),
        ("Edge", 0x40424C, 0xD1D5DE),
        ("Field", 0x23252B, 0xF8F9FB),
        ("InputEdge", 0x777E90, 0x82899A),
        ("Text", 0xE7E9EF, 0x1B202D),
        ("Sub", 0xC5CAD6, 0x404457),
        ("SourceInk", 0xABB2C1, 0x515D70),
        ("Muted", 0xA0A7B8, 0x596379),
        ("Disabled", 0x868A9D, 0x777B8B),
        ("Accent", 0xBBB5FF, 0x4938B6),
        ("Selection", 0x272940, 0xEEEDFC),
        ("OnBrand", 0xFFFFFF, 0xFFFFFF),
        ("Brand", 0x5D51CA, 0x5443BD),
        ("Command", 0xE3E2FC, 0x302A55),
        ("OnCommand", 0x242044, 0xF5F4FF),
        ("Focus", 0xCEC5FF, 0x503AC5),
        ("ActiveLine", 0xA69AFF, 0x6254C8),
        ("Success", 0x7ADCC2, 0x046B53),
        ("Amber", 0xF8C576, 0x8B4A01),
        ("Caution", 0x392E22, 0xFFF3DA),
        ("Info", 0x9AC8FF, 0x32549E),
        ("Coral", 0xFFA998, 0xB83040),
        ("Wave", 0x657D93, 0x57738A),
        ("ActiveWave", 0x79C9BC, 0x247266),
        ("Signal", 0x96E5D4, 0x026B5A),
        ("SignalBed", 0x223A3A, 0xD5F1EC),
        ("Clip", 0x292C34, 0xE4E7EF),
        ("Playhead", 0xFFB48D, 0xC54334),
        ("Key", 0x32343D, 0xE6E7EF),
        ("Match", 0x51401F, 0xFDE492),
    ];

    // A trigger can run while its template children are still being created.
    // Keep the system motion preference on the control itself.
    public static readonly DependencyProperty MotionEnabledProperty = DependencyProperty.RegisterAttached(
        "MotionEnabled", typeof(bool), typeof(Palette), new PropertyMetadata(false));
    public static bool GetMotionEnabled(DependencyObject control) => (bool)control.GetValue(MotionEnabledProperty);
    public static void SetMotionEnabled(DependencyObject control, bool enabled) => control.SetValue(MotionEnabledProperty, enabled);

    public static bool IsLight { get; private set; }
    public static bool Motion => SystemParameters.ClientAreaAnimation && !SystemParameters.HighContrast;
    private static bool contrast;

    private static Color SystemInk(string key) => key switch
    {
        "Background" or "Rail" or "Panel" or "Field" or "Key" or "Raised" or "Selection" or
            "Caution" or "Hover" or "Match" or "Clip" => SystemColors.WindowColor,
        "Command" or "Brand" or "SignalBed" => SystemColors.HighlightColor,
        "OnCommand" or "OnBrand" or "ActiveWave" or "Signal" => SystemColors.HighlightTextColor,
        "Disabled" => SystemColors.GrayTextColor,
        _ => SystemColors.WindowTextColor
    };

    public static void Apply(bool light)
    {
        var resources = Application.Current.Resources;
        resources["Motion"] = Motion;
        if (IsLight == light && contrast == SystemParameters.HighContrast && resources.Contains("Panel")) return;
        contrast = SystemParameters.HighContrast;
        IsLight = light;
        resources["StateOutline"] = contrast ? SystemColors.WindowTextBrush : Brushes.Transparent;
        foreach (var (key, dark, bright) in Colors)
        {
            uint rgb = light ? bright : dark;
            var brush = new SolidColorBrush(contrast ? SystemInk(key) : Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb));
            brush.Freeze();
            resources[key] = brush;
        }
    }
}
