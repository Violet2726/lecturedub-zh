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
        : base(previous == null ? "导入视频" : "生成设置", previous == null ? "创建任务" : "保存设置", 628)
    {
        var initial = previous ?? new Options();
        bool many = files.Length > 1;
        var source = new DockPanel();
        if (Project.Thumbnail(media?.Poster) is { } thumbnail)
        {
            source.Children.Add(new Image
            {
                Source = thumbnail,
                Width = 104,
                Height = 60,
                Stretch = Stretch.Uniform,
                Margin = new Thickness(0, 0, 14, 0)
            });
        }
        var summary = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        var name = Text(many ? $"已选择 {files.Length} 个视频" : Path.GetFileName(files[0]), "Text", 15, true);
        name.TextWrapping = TextWrapping.NoWrap;
        name.TextTrimming = TextTrimming.CharacterEllipsis;
        name.ToolTip = many ? string.Join("\n", files.Take(8)) : files[0];
        summary.Children.Add(name);
        summary.Children.Add(Text(media == null ? "每个视频独立建任务，按选择顺序处理" :
            $"{Format.Clock(media.Duration)}   ·   {media.Width} × {media.Height}   ·   {media.Codec.ToUpperInvariant()}   ·   {media.AudioStreams} 条音轨", "Muted", 12));
        source.Children.Add(summary);
        PanelFor(source);

        if (previous == null)
        {
            Section("导入后");
            var choices = new UniformGrid { Columns = 4 };
            Body.Children.Add(new Border
            {
                Background = (Brush)FindResource("Panel"), CornerRadius = new CornerRadius(8),
                Padding = new Thickness(4), Child = choices
            });
            var hint = Add("", "Muted", 13);
            hint.Margin = new Thickness(0, 8, 0, 0);
            void Mode(string icon, string label, string? stop, string action, string help)
            {
                var symbol = new ContentControl
                {
                    Style = (Style)FindResource("Glyph"), Content = FindResource("Icon." + icon),
                    Margin = new Thickness(0, 0, 7, 0)
                };
                var radio = new RadioButton
                {
                    GroupName = "mode", Style = (Style)FindResource("Tab"), Padding = new Thickness(3, 8, 3, 8),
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

        Func<string?> Input(string label, string filter, string? original, string hint, bool required = false)
        {
            var field = FileField(label, filter, original, hint);
            return () =>
            {
                var path = PathValue(field);
                if (path.Length == 0 && !required) return null;
                if (!MatchesFilter(filter, path) || !Workspace.IsLocal(path) || !File.Exists(path))
                {
                    field.Focus();
                    field.BringIntoView();
                    throw new IOException($"{label}需要本地文件。请选择 {filter.Split('|')[1]}。");
                }
                return Path.GetFullPath(path);
            };
        }

        Section("字幕");
        const string subtitles = "UTF-8 字幕|*.srt;*.vtt";
        Func<string?> english = () => initial.English, chinese = () => initial.Chinese;
        if (many) Add("每个视频自动匹配同名 .en.srt、.en.vtt 或单条内嵌英文轨，缺少时自动识别。", "Muted", 13);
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
        var existing = Check("保留画面中已有的字幕，不再叠加双语字幕", initial.Subtitles == "existing");
        var keep = Check("另存一条可切换的英文原声音轨", initial.KeepOriginal);
        MoreOptions("更多设置    ·    音色、术语、背景音", previous != null);
        var voice = Input("参考音色", "音频|*.wav;*.flac;*.m4a;*.mp3;*.aac;*.ogg", initial.Reference, "自动从原片选择清晰的人声");
        var terms = Input("术语表", "JSON 术语表|*.json", initial.Glossary, "可选，指定术语译法与读音");
        var dry = Check("纯干声素材，跳过人声分离并移除背景", initial.NoSeparate);
        dry.IsEnabled = !fixedSource;
        if (fixedSource) dry.ToolTip = "分离方式与原音轨绑定，需要更改时请另建任务。";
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
            db.Text = dry.IsChecked == true ? "关闭" : $"{slider.Value:0} dB";
        }
        slider.ValueChanged += (s, e) => Changed(s, e);
        dry.Checked += Changed;
        dry.Unchecked += Changed;
        Changed(null, new RoutedEventArgs());
        strip.Children.Add(Text("背景音量    "));
        DockPanel.SetDock(db, Dock.Right);
        strip.Children.Add(db);
        strip.Children.Add(slider);
        Body.Children.Add(strip);
        Add("只使用获准处理的片源和音色。请向听众标明 AI 配音。", "Muted", 12);
        Accept.Click += (_, _) =>
        {
            try
            {
                Options = new Options(english(), chinese(), voice(), terms(),
                    dry.IsChecked == true, keep.IsChecked == true, existing.IsChecked == true ? "existing" : "bilingual",
                    slider.Value);
                DialogResult = true;
            }
            catch (Exception ex) { ShowError(ex.Message); }
        };
    }
}
