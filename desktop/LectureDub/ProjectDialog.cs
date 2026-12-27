using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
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
        Body.Children.Add(new Border
        {
            Background = (Brush)FindResource("Panel"),
            CornerRadius = new CornerRadius(7),
            Child = source,
            Padding = new Thickness(12, 8, 12, 8)
        });

        if (previous == null)
        {
            Section("创建后");
            var choices = new WrapPanel();
            Body.Children.Add(choices);
            var hint = Add("", "Muted", 12);
            void Mode(string label, string? stop, string action, string help)
            {
                var radio = Choice(label, "mode", false);
                Body.Children.Remove(radio);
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
            Mode("直接生成成片", null, "创建并生成", "完成译配、回听和混音，生成带字幕的中文配音视频。");
            Mode("先校对译稿", "translate", "生成译稿", "先检查双语稿和术语，确认后再合成配音。");
            Mode("先预听配音", "align", "生成预听", "先听未混音的中文人声。预览会占用约一份原视频的额外空间。");
            Mode("仅导入", "import", "创建任务", "仅加入任务库，可稍后设置字幕和配音选项。");
        }

        Section("字幕");
        const string subtitles = "UTF-8 字幕|*.srt;*.vtt";
        TextBox? english = null, chinese = null;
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
                    english = FileField("英文原稿", subtitles, initial.English, hint: detected);
                if (!fixedSource || missingChinese)
                    chinese = FileField("中文定稿", subtitles, initial.Chinese, hint: "自动翻译，已有定稿时可选择字幕文件");
                if (fixedSource) Add("指定字幕已移走。请重新指定原文件，工作稿修改会进行冲突检查。", "Amber", 12);
            }
            else Add("直接在双语稿中修订已导入的字幕。更换整份字幕请另建任务。", "Muted", 12);
        }
        var existing = Check("画面已有字幕，保留原画面，不再压入双语字幕", initial.Subtitles == "existing");
        var keep = Check("另存一条可切换的英文原声音轨", initial.KeepOriginal);
        MoreOptions("更多设置    ·    音色、术语、背景音", previous != null);
        var voice = FileField("参考音色", "音频|*.wav;*.flac;*.m4a;*.mp3;*.aac;*.ogg", initial.Reference, hint: "自动从原片选择清晰的人声");
        var terms = FileField("术语表", "JSON 术语表|*.json", initial.Glossary, hint: "可选，指定术语译法与读音");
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
                static string? InputPath(TextBox? field, string? locked = null)
                {
                    if (field == null) return locked;
                    var text = field.Text.Trim();
                    if (text.Length == 0 && locked == null) return null;
                    if (!Workspace.IsLocal(text) || !File.Exists(text))
                        throw new IOException("本地文件不存在，请重新选择。" + text);
                    return Path.GetFullPath(text);
                }
                Options = new Options(InputPath(english, fixedSource ? initial.English : null),
                    InputPath(chinese, fixedSource ? initial.Chinese : null), InputPath(voice), InputPath(terms),
                    dry.IsChecked == true, keep.IsChecked == true, existing.IsChecked == true ? "existing" : "bilingual",
                    slider.Value);
                DialogResult = true;
            }
            catch (Exception ex) { ShowError(ex.Message); }
        };
    }
}
