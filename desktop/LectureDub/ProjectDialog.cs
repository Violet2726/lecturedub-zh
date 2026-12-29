using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;

namespace LectureDub;

internal sealed class ProjectDialog : Dialogs
{
    public Options Options { get; private set; } = new();
    public bool Generate { get; private set; }
    public string? Stop { get; private set; }

    public ProjectDialog(string[] files, MediaInfo? media, Options? previous = null, bool fixedSource = false)
        : base(previous == null ? "导入视频" : "生成设置", previous == null ? "创建任务" : "保存设置", 628,
            previous == null ? "Plus" : "Settings")
    {
        var initial = previous ?? new Options();
        bool many = files.Length > 1;
        bool choose = !fixedSource && media?.AudioTracks is { Length: > 1 };
        MediaSummary(files, media, choosingAudio: choose);
        ListBox? tracks = null;
        if (choose)
        {
            Section("讲解音轨");
            tracks = new ListBox
            {
                MaxHeight = 128,
                ItemsSource = media!.AudioTracks!.Select((t, i) => t.Description(i + 1)).ToArray(),
                ItemTemplate = (DataTemplate)FindResource("AudioItem")
            };
            AutomationProperties.SetName(tracks, "讲解音轨");
            tracks.SelectedIndex = media.AudioOrdinal;
            tracks.Loaded += (_, _) => tracks.ScrollIntoView(tracks.SelectedItem);
            Body.Children.Add(new Border
            {
                Background = (Brush)FindResource("Field"), CornerRadius = (CornerRadius)FindResource("PanelCorner"),
                Padding = new Thickness(4), Child = tracks
            });
            Add(previous == null ? "不确定哪条是讲解？选“仅导入”试听原片。首次生成前可在生成设置中改选。" :
                "保存设置后可试听原片。开始生成后，切换音轨需另建任务。", "Muted", 12);
        }
        else if (media is { AudioStreams: > 1 })
            Add("讲解音轨与当前任务绑定。更换音轨请重新导入视频。", "Muted", 12);

        if (previous == null)
        {
            Section("处理目标");
            var choices = new UniformGrid { Columns = 4 };
            Body.Children.Add(new Border
            {
                Background = (Brush)FindResource("Field"), CornerRadius = (CornerRadius)FindResource("PanelCorner"),
                Padding = new Thickness(4), Child = choices
            });
            var hint = Add("", "Muted", 13);
            hint.Margin = new Thickness(0, 10, 0, 0);
            void Mode(string icon, string label, string? stop, string action, string help)
            {
                var symbol = new ContentControl
                {
                    Style = (Style)FindResource("Glyph"), Content = FindResource("Icon." + icon),
                    Margin = new Thickness(0, 0, 7, 0)
                };
                var radio = new RadioButton
                {
                    GroupName = "mode", Style = (Style)FindResource("Goal"), Padding = new Thickness(3, 8, 3, 8),
                    Content = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Children = { symbol, new TextBlock { Text = label } }
                    }
                };
                AutomationProperties.SetName(radio, label);
                AutomationProperties.SetHelpText(radio, help);
                choices.Children.Add(radio);
                radio.Checked += (_, _) =>
                {
                    Generate = stop != "import";
                    Stop = Generate ? stop : null;
                    hint.Text = help;
                    Accept.Content = action;
                };
                radio.IsChecked = stop == null;
            }
            Mode("Spark", "生成成片", null, "创建并生成", "完成翻译、配音、回听和混音，生成中文配音视频。");
            Mode("Captions", "先校对译稿", "translate", "生成译稿", "先检查双语稿和术语，确认后再合成配音。");
            Mode("Headphones", "先预听配音", "align", "生成预听", "先听未混音的中文人声。预览需要额外预留约一份原视频的空间。");
            Mode("Folder", "仅导入", "import", "创建任务", "加入任务库，稍后再生成。");
        }

        Action? revealMore = null;
        Func<string?> Input(string label, string filter, string? original, string hint, bool required = false)
        {
            var field = FileField(label, filter, original, hint, optional: !required);
            return () =>
            {
                var path = PathValue(field);
                if (path.Length == 0 && !required) return null;
                if (!MatchesFilter(filter, path) || !Workspace.IsLocal(path) || !File.Exists(path))
                {
                    if (!field.IsVisible) revealMore?.Invoke();
                    FocusIssue(field);
                    string formats = filter.Split('|')[1].Replace("*.", "").Replace(";", "、").ToUpperInvariant();
                    throw new IOException(!MatchesFilter(filter, path)
                        ? $"{label}支持 {formats} 文件。请选择相应格式的本地文件。"
                        : $"找不到{label}。请检查文件位置，或重新选择。");
                }
                return Path.GetFullPath(path);
            };
        }

        Section("字幕与原声");
        const string subtitles = "UTF-8 字幕|*.srt;*.vtt";
        Func<string?> english = () => initial.English, chinese = () => initial.Chinese;
        if (many) Add("逐个自动选择音轨。需手动选轨时，单独导入或选“仅导入”后逐个设置。自动匹配同名 .en.srt、.en.vtt 或单条内嵌英文字幕，缺少时识别语音。", "Muted", 13);
        else
        {
            string? sidecar = new[] { ".en.srt", ".en.vtt" }.Select(ext => Path.ChangeExtension(files[0], ext)).FirstOrDefault(File.Exists);
            string detected = sidecar != null ? "自动使用 " + Path.GetFileName(sidecar) :
                media?.EnglishStream != null ? "自动使用内嵌英文字幕" : "自动识别英文语音";
            bool missingEnglish = initial.English != null && !File.Exists(initial.English);
            bool missingChinese = initial.Chinese != null && !File.Exists(initial.Chinese);
            if (!fixedSource || missingEnglish || missingChinese)
            {
                if (!fixedSource || missingEnglish)
                    english = Input("英文原稿", subtitles, initial.English, detected, fixedSource);
                if (!fixedSource || missingChinese)
                    chinese = Input("中文定稿", subtitles, initial.Chinese, "自动翻译，或拖入已有的 SRT / VTT 字幕", fixedSource);
                if (fixedSource) Add("指定字幕已移走。请重新指定原文件，工作稿修改会进行冲突检查。", "Amber", 12);
            }
            else Add("直接在双语稿中修订已导入的字幕。更换整份字幕请另建任务。", "Muted", 12);
        }
        var existing = Check("保留原片画面，不叠加双语字幕", initial.Subtitles == "existing");
        var keep = Check("在成片中保留可切换的原声音轨", initial.KeepOriginal);
        revealMore = MoreOptions("更多设置", "音色、术语与背景音", previous != null);
        var voice = Input("参考音色", "音频|*.wav;*.flac;*.m4a;*.mp3;*.aac;*.ogg", initial.Reference, "自动从原片选择清晰的人声");
        var terms = Input("术语表", "JSON 术语表|*.json", initial.Glossary, "可选，指定术语译法与读音");
        var dry = Check("纯干声素材，跳过人声分离并移除背景", initial.NoSeparate);
        dry.IsEnabled = !fixedSource;
        if (fixedSource)
        {
            dry.ToolTip = "分离方式与原音轨绑定，需要更改时请另建任务。";
            ToolTipService.SetShowOnDisabled(dry, true);
        }
        var strip = new DockPanel { Margin = new Thickness(0, 5, 0, 2) };
        var db = Text("", "Accent", 13);
        db.Width = 64;
        db.TextAlignment = TextAlignment.Right;
        var slider = new Slider
        {
            Minimum = -30,
            Maximum = 6,
            Value = initial.BgDb,
            TickFrequency = 1,
            IsSnapToTickEnabled = true,
            IsMoveToPointEnabled = true,
            VerticalAlignment = VerticalAlignment.Center
        };
        AutomationProperties.SetName(slider, "背景音增益");
        void Changed(object? s, RoutedEventArgs e)
        {
            strip.IsEnabled = dry.IsChecked != true;
            db.Foreground = (Brush)FindResource(strip.IsEnabled ? "Accent" : "Disabled");
            db.Text = dry.IsChecked == true ? "关闭" : $"{slider.Value:0} dB";
        }
        slider.ValueChanged += (s, e) => Changed(s, e);
        dry.Checked += Changed;
        dry.Unchecked += Changed;
        Changed(null, new RoutedEventArgs());
        var volumeLabel = Text("背景音量", "Sub", 13);
        volumeLabel.VerticalAlignment = VerticalAlignment.Center;
        volumeLabel.Width = 85;
        strip.Children.Add(volumeLabel);
        DockPanel.SetDock(db, Dock.Right);
        strip.Children.Add(db);
        strip.Children.Add(slider);
        Body.Children.Add(strip);
        Add("只使用获准处理的片源和音色。请向听众标明 AI 配音。", "Muted", 12);
        Accept.Click += (_, _) =>
        {
            try
            {
                if (tracks is { SelectedIndex: < 0 })
                {
                    tracks.Focus();
                    ShowError("请选择一条讲解音轨。");
                    return;
                }
                Options = new Options(english(), chinese(), voice(), terms(),
                    dry.IsChecked == true, keep.IsChecked == true, existing.IsChecked == true ? "existing" : "bilingual",
                    slider.Value, tracks == null ? initial.AudioTrack : tracks.SelectedIndex + 1);
                DialogResult = true;
            }
            catch (Exception ex) { ShowError(ex.Message); }
        };
    }
}
