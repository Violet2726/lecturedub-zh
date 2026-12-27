using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.TextFormatting;

namespace LectureDub;

public partial class App : Application
{
    private Mutex? instance;

    // Canvas text and controls resolve the same font lists, including private fonts.
    internal static Typeface Face(string key) => new((FontFamily)Current.FindResource(key),
        FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);

    internal static Typeface Body { get; private set; } = null!;

    // All visible transcript rows are formatted on the single UI dispatcher.
    internal static TextFormatter Formatter { get; } = TextFormatter.Create(TextFormattingMode.Ideal);

    internal static void ApplyFont(bool system)
    {
        var family = system ? SystemFonts.MessageFontFamily : (FontFamily)Current.FindResource("StudioFont");
        if (family.Equals(Body?.FontFamily)) return;
        Body = new Typeface(family, FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);
        Current.Resources["Body"] = family;
        // WPF 10 glyphrunslave.cpp: Ideal + Aliased selects the font's recommended
        // DirectWrite rasterizer and blends in grayscale. Display + Aliased would
        // be bilevel. Keep the metric and rendering modes paired on every surface.
        Current.Resources["TextRaster"] = system ? TextRenderingMode.Auto : TextRenderingMode.Aliased;
    }

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        SetCurrentProcessExplicitAppUserModelID("Violet.LectureDub.Studio");
        instance = new Mutex(true, @"Local\LectureDubZH.Studio", out bool owner);
        if (!owner)
        {
            // Another editor owns the catalog, including its unsaved drafts.
            foreach (var existing in Process.GetProcessesByName("LectureDub"))
            {
                using (existing)
                {
                    var handle = existing.MainWindowHandle;
                    if (existing.Id == Environment.ProcessId || handle == 0) continue;
                    if (IsIconic(handle)) ShowWindow(handle, 9);
                    SetForegroundWindow(handle);
                    break;
                }
            }
            Shutdown();
            return;
        }
        try
        {
            var workspace = new Workspace(Workspace.Home);
            Directory.CreateDirectory(workspace.Root);
            var shell = new MainWindow(workspace, new Engine(workspace));
            MainWindow = shell;
            shell.Show();
        }
        catch (Exception ex)
        {
            MessageBox.Show("工作站无法启动。\n" + ex.Message, "LectureDub", MessageBoxButton.OK, MessageBoxImage.Error);
            Shutdown(1);
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        Formatter.Dispose();
        instance?.Dispose();
        base.OnExit(e);
    }

    [DllImport("shell32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);
    [DllImport("user32.dll")] private static extern bool IsIconic(nint hwnd);
    [DllImport("user32.dll")] private static extern bool ShowWindow(nint hwnd, int command);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint hwnd);
}
