using System.Windows;
using System.Windows.Media;

namespace LectureDub;

// The text renderer, waveform and WPF controls use the same opaque sRGB colors.
internal static class Palette
{
    private static readonly (string Key, uint Dark, uint Light)[] Colors =
    [
        ("Background", 0x121317, 0xF4F5F9),
        ("Panel", 0x1C1D23, 0xFFFFFF),
        ("Rail", 0x17181D, 0xF6F7FA),
        ("Raised", 0x2B2D36, 0xE8EBF1),
        ("Hover", 0x25272E, 0xF1F3F8),
        ("Divider", 0x32343E, 0xE1E4EC),
        ("Edge", 0x41444F, 0xCDD1DE),
        ("Field", 0x22242B, 0xF7F8FC),
        ("InputEdge", 0x767D92, 0x83899C),
        ("Text", 0xF2F2F7, 0x1B1C27),
        ("Sub", 0xC7CAD6, 0x43475A),
        ("SourceInk", 0xB9BBCB, 0x52586A),
        ("Muted", 0xA8ADBF, 0x53596D),
        ("Disabled", 0x868A9D, 0x777B8B),
        ("Accent", 0xC3B9FF, 0x5135B2),
        ("Selection", 0x302D46, 0xEEEBFF),
        ("OnBrand", 0xFFFFFF, 0xFFFFFF),
        ("Brand", 0x6A50DB, 0x5841C7),
        ("Command", 0xE6E1FF, 0x2D2853),
        ("OnCommand", 0x292342, 0xF8F7FF),
        ("Focus", 0xCEC5FF, 0x503AC5),
        ("ActiveLine", 0xB3A6FF, 0x6550D2),
        ("Success", 0x7ADCC2, 0x046B53),
        ("Amber", 0xF8C576, 0x8B4A01),
        ("Caution", 0x392E22, 0xFFF3DA),
        ("Info", 0x9AC8FF, 0x32549E),
        ("Coral", 0xFFA59C, 0xB32F42),
        ("Wave", 0x5F8496, 0x557D8C),
        ("ActiveWave", 0x65B9AF, 0x2F8072),
        ("Signal", 0x97E6D8, 0x006954),
        ("SignalBed", 0x233A3D, 0xD4F0EC),
        ("Clip", 0x2A2E38, 0xE3E7F1),
        ("Playhead", 0xFFB18F, 0xC6432B),
        ("Key", 0x343642, 0xE5E7F0),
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
            "Caution" or "Hover" or "Match" or "SignalBed" or "Clip" => SystemColors.WindowColor,
        "Command" or "Brand" => SystemColors.HighlightColor,
        "OnCommand" or "OnBrand" => SystemColors.HighlightTextColor,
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
