using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace LectureDub;

internal sealed class ProjectDialog : Dialogs
{
    public Options Options { get; private set; } = new();
    public bool Generate { get; private set; }
    public string? Stop { get; private set; }

    public ProjectDialog(string[] files, Options? previous, bool fixedSource = false)
        : base(previous == null ? "导入视频" : "生成设置", previous == null ? "创建任务" : "保存设置", 600)
    {
        var initial = previous ?? new Options();
        bool many = files.Length > 1;
        Add(many ? $"已选择 {files.Length} 个视频" : Path.GetFileName(files[0]), "Accent", 15, true);
        Add(many ? "每个视频建立独立任务。可自动读取每个片源同名的 .en.srt 或 .en.vtt。" :
            "优先使用同名英文字幕或唯一的内嵌英文文本轨。没有字幕时自动识别。", "Muted", 13);

        Section("声音与画面");
        var keep = Check("保留可切换的英文原声音轨", initial.KeepOriginal);
        var existing = Check("画面已有硬字幕，不再压入双语字幕", initial.Subtitles == "existing");
        var dry = Check("纯干声素材，跳过分离并移除原背景", initial.NoSeparate);
        dry.IsEnabled = !fixedSource;
        if (fixedSource) dry.ToolTip = "首次生成后分离方式固定，请为其他方式创建独立任务。";
        var strip = new DockPanel { Margin=new Thickness(0,8,0,2) };
        var db = Text("", "Accent",13);
        db.Width = 64;
        db.TextAlignment = TextAlignment.Right;
        var slider = new Slider
        {
            Minimum = -30, Maximum = 6, Value = initial.BgDb, TickFrequency=1,
            IsSnapToTickEnabled=true, IsMoveToPointEnabled=true, VerticalAlignment=VerticalAlignment.Center
        };
        AutomationProperties.SetName(slider,"背景音增益");
        void Changed(object? s, RoutedEventArgs e)
        {
            strip.IsEnabled = dry.IsChecked != true;
            db.Text = dry.IsChecked == true ? "关闭" : $"{slider.Value:0} dB";
        }
        slider.ValueChanged += (s,e) => Changed(s,e);
        dry.Checked += Changed;
        dry.Unchecked += Changed;
        Changed(null,new RoutedEventArgs());
        strip.Children.Add(Text("背景音量    "));
        DockPanel.SetDock(db,Dock.Right);
        strip.Children.Add(db);
        strip.Children.Add(slider);
        Body.Children.Add(strip);
        Section("可选输入");
        const string subtitles = "UTF-8 字幕|*.srt;*.vtt";
        var english = many ? null : FileField("英文字幕",subtitles,initial.English);
        var chinese = many ? null : FileField("中文定稿",subtitles,initial.Chinese);
        if (fixedSource)
        {
            if (english?.Parent is DockPanel en) en.IsEnabled=false;
            if (chinese?.Parent is DockPanel zh) zh.IsEnabled=false;
            Add("已导入字幕的任务直接修订工作稿。替换整份字幕时可另建任务。","Muted",12);
        }
        var terms = FileField("术语表","JSON 术语表|*.json",initial.Glossary);
        var voice = FileField("参考音色","音频|*.wav;*.flac;*.m4a;*.mp3;*.aac;*.ogg",initial.Reference);
        Add("默认从原片自动选择参考。仅使用获授权的人声和视频。","Muted",12);

        RadioButton? create = null, draft = null, preview = null;
        if (previous == null)
        {
            Section("创建后");
            var choices = new WrapPanel();
            foreach (var radio in new[]
            {
                Choice("直接生成成片","mode",true),
                draft = Choice("先校对译稿","mode",false),
                preview = Choice("先预听配音","mode",false),
                create = Choice("仅导入","mode",false)
            })
            {
                Body.Children.Remove(radio);
                choices.Children.Add(radio);
            }
            Body.Children.Add(choices);
        }
        Accept.Click += (_,_) =>
        {
            try
            {
                static string? InputPath(TextBox? field)
                {
                    var text = field?.Text.Trim();
                    if (string.IsNullOrEmpty(text)) return null;
                    if (!Workspace.IsLocal(text) || !File.Exists(text)) throw new IOException("本地文件不存在。"+text);
                    return Path.GetFullPath(text);
                }
                Options = new Options(InputPath(english),InputPath(chinese),InputPath(voice),InputPath(terms),
                    dry.IsChecked == true, keep.IsChecked == true, existing.IsChecked == true ? "existing" : "bilingual",
                    slider.Value);
                Stop = draft?.IsChecked == true ? "translate" : preview?.IsChecked == true ? "align" : null;
                Generate = previous == null && create?.IsChecked != true;
                DialogResult = true;
            }
            catch (Exception ex) { ShowError(ex.Message); }
        };
    }
}
