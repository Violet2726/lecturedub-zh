using System.ComponentModel;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Input;

namespace LectureDub;

public partial class MainWindow
{
    private List<ReviewRow> rows = [];
    private readonly EditHistory history = new();
    private ICollectionView? view;
    private ReviewRow? current;
    private string filter = "all";
    private readonly List<ReviewRow> hits = [];
    private bool following, changingAudio;
    private long? draftSince;
    private int storedVolume = 80;
    private int rateIndex = 1;
    private readonly float[] rates = [0.75f, 1f, 1.25f, 1.5f];
    private bool Dirty => rows.Any(row => row.Dirty);
    private bool TimePending => current != null &&
        (!Format.TryTime(FromTime.Text, out var from) || !Format.TryTime(ToTime.Text, out var to) ||
         from != current.Value.Start || to != current.Value.End);
    // Keep an exact seek within the chosen sentence. Auditioning neighbours
    // or editing a cue while playback continues must not change the edit target.
    private int ReviewPosition => current is { Value: var cue } &&
        (SeekBar.Value < cue.Start || SeekBar.Value >= cue.End) ? cue.Start : (int)SeekBar.Value;
    private Cue[] DraftCues => rows.Select(row => row.Value).ToArray();

    private Draft? ReadDraft(Project project)
    {
        try { return workspace.GetDraft(project); }
        catch (InvalidDataException)
        {
            project.HasDraft = true;
            if (!Dialogs.Notice(this, "草稿无法读取",
                $"“{project.Name}”的本地草稿损坏。可将原文件完整保留为备份，打开上次保存的工作稿。取消将保持文件原状。",
                "备份并载入")) throw;
            string path = workspace.PreserveInvalidDraft(project);
            Warn("已载入上次保存的工作稿。草稿原件已备份为 " + Path.GetFileName(path), "draft");
            return null;
        }
    }

    private void Bind(Document? doc)
    {
        binding = true;
        try
        {
            // An unreadable draft must never be cleared by autosave on the next navigation.
            var draft = active != null && doc != null ? ReadDraft(active) : null;
            draftTimer.Stop();
            draftSince = null;
            history.Clear();
            document = doc;
            current = null;
            rows = doc == null || active == null ? [] :
                doc.Lines.Select(line => new ReviewRow(line, active.Checked.Contains(line.Identity))).ToList();
            LayoutPreview();
            if (active != null && doc != null)
            {
                active.Revision = doc.Revision;
                active.HasDraft = draft != null;
                if (draft != null)
                {
                    if (draft.Revision == doc.Revision && draft.Cues.Length == rows.Count)
                    {
                        for (int n = 0; n < rows.Count; n++) rows[n].Change(draft.Cues[n]);
                    }
                    else if (draft.Cues.SequenceEqual(DraftCues)) workspace.ClearDraft(active);
                    else
                    {
                        string copy = workspace.ArchiveDraft(active, draft);
                        Warn("外部稿件已变化，草稿已另存为 " + Path.GetFileName(copy), "draft");
                    }
                }
                if (!string.IsNullOrEmpty(doc.Warning)) Warn(doc.Warning);
            }
            int position = active?.Position ?? 0;
            // A draft may contain unfinished text or overlapping but ordered cues.
            // Keep it editable. Resolve ambiguity before using the playback clock.
            int? unfinished = draft != null && doc != null ? ReviewRow.Invalid(rows, doc.Media.Duration) : null;
            if (unfinished is int issue)
            {
                position = rows[issue].Value.Start;
                Warn($"已恢复草稿。第 {issue + 1} 句的文字或时间需要修正，保存后才能更新成片。");
            }
            int i = unfinished ?? ReviewRow.At(rows, position);
            if (i < 0) i = rows.FindIndex(r => r.Value.Start >= position);
            // A save may remove the selected sentence from a review filter. Subsequent
            // actions (mark, edit reading, edit source) must still target that sentence.
            if (i >= 0 && !rows[i].Matches(filter, "")) AllTab.IsChecked = true;
            view = CollectionViewSource.GetDefaultView(rows);
            view.Filter = item => ((ReviewRow)item).Matches(filter, "");
            Lines.ItemsSource = view;
            FindMatches();
            var media = active?.Media;
            Track.Reset(media?.Duration ?? 0, doc == null ? [] : doc.Waveform, rows);
            SetSeekRange(media?.Duration ?? 0, position);
            PlayTime.Text = Format.Clock(position, true);
            if (active != null)
            {
                var row = i >= 0 ? rows[i] : view.Cast<ReviewRow>().FirstOrDefault();
                Lines.SelectedItem = row;
                SetEditor(row);
                RevealAfterLayout();
                if (doc != null) ShowPreview(CanHear, position);
            }
            else SetEditor(null);
        }
        finally { binding = false; }
        UpdateControls();
        // The queue records the final state after a successful bind or recovery.
        if (active != null && doc != null && active != running)
        {
            try { workspace.Save(active); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                Warn("已载入工作稿，任务库状态尚未写入。" + ex.Message);
            }
        }
    }

    private void SetEditor(ReviewRow? row)
    {
        bool previous = binding;
        binding = true;
        try
        {
            current = row;
            if (reading) LabelPosition();
            Anchor(true);
            ShowHitNumber();
            Inspector.Visibility = ShowIf(row != null);
            NoSelection.Visibility = ShowIf(row == null);
            Track.CanEdit = Editable && row != null;
            Track.Select(row);
            EvidenceBox.Visibility = ShowIf(row != null);
            if (row == null) return;
            EditScroll.ScrollToHome();
            EditNumber.Text = "#" + row.Number;
            EnglishText.Text = string.IsNullOrEmpty(row.English) ? "此时段没有对应英文" : row.English;
            EnglishEdit.IsEnabled = row.Original.Sources.Length != 0;
            Chinese.IsUndoEnabled = false;
            Chinese.Text = row.Chinese;
            SetTimeText(row);
            RefreshLine();
        }
        finally { binding = previous; }
    }

    private void SetTimeText(ReviewRow row)
    {
        bool previous = binding;
        binding = true;
        try
        {
            FromTime.Text = Format.Clock(row.Value.Start, true);
            ToTime.Text = Format.Clock(row.Value.End, true);
        }
        finally { binding = previous; }
    }

    private void RefreshLine()
    {
        if (current is not { } row) return;
        var line = row.Original;
        DurationText.Text = $"{(row.Value.End - row.Value.Start) / 1000.0:0.00} 秒";
        UndoLine.IsEnabled = row.Dirty;
        MarkText.Text = row.Reviewed ? "已核对" : "核对并继续";
        MarkButton.Style = (Style)FindResource(row.Reviewed ? "Reviewed" : "Primary");
        MarkButton.ToolTip = row.Reviewed ? "点击撤销本句核对。Ctrl+Enter 继续，保留标记" :
            "核对本句，跳到下一句未核对的字幕   Ctrl+Enter";
        EditSummary.Text = row.Dirty ? "等待保存" : line.Speed is double speed ?
            $"调速 {speed:0.00}×    ·    {(line.Take == 1 ? "重读" : "首读")}" : "校订译稿";
        EditSummary.ToolTip = !row.Dirty && line.RawMs is int raw ?
            $"原始录音 {raw / 1000d:0.00} 秒，实际发声 {line.FittedMs / 1000d:0.00} 秒" : null;
        var evidence = line.TranslationChecks.Select(e =>
            $"{(row.Reviewed ? "机检记录" : e.Level == "conflict" ? "存在差异" : "待确认")}  ·  {e.Message}" +
            (string.IsNullOrWhiteSpace(e.Expected) ? "" : $"    原文 {e.Expected}") +
            (string.IsNullOrWhiteSpace(e.Observed) ? "" : $"    译文 {e.Observed}"));
        var other = line.Notes.Where(note => !line.TranslationChecks.Any(e => e.Message == note));
        EvidenceText.Text = row.Dirty ? "" : string.Join("\n", evidence.Concat(other));
        bool needsReading = line.CustomSpoken && row.Dirty;
        if (needsReading)
            EvidenceText.Text = "原句的指定读稿已保留。文字或时间改变后，请重新确认读法。";
        EvidenceText.SetResourceReference(TextBlock.ForegroundProperty, row.Reviewed ? "Sub" : "Amber");
        EvidenceText.Visibility = ShowIf(EvidenceText.Text.Length > 0);
        string reason = needsReading ? "改动待保存 · 请重新确认读法" :
            !row.Dirty && !row.Reviewed && !row.Flagged && document?.Stage == "edited"
                ? "译稿已保存 · 配音待更新" : row.Assessment;
        EvidenceSummary.Text = $"#{row.Number}   {reason}";
        EvidenceIcon.Content = FindResource(row.Reviewed ? "Icon.Check" : row.Flagged || needsReading ? "Icon.Warn" : "Icon.Info");
        EvidenceBox.SetResourceReference(ForegroundProperty, row.Reviewed ? "Success" :
            needsReading || row.NeedsReview ? "Amber" : row.Dirty ? "Info" : "Muted");
        EvidenceBox.ToolTip = row.Hint + "\n查看读稿与回听";
        VoiceTab.ToolTip = EvidenceText.Text.Length > 0 ? EvidenceText.Text : "核对实际读法和回听结果";
        ReadTitle.Text = line.CustomSpoken && !row.Dirty ? "指定读稿" :
            document?.Stage is "translate" or "edited" ? "拟读文本" : "配音读稿";
        Spoken.Text = row.Dirty ? "保存后更新朗读稿" : line.Spoken;
        Heard.Text = row.Dirty ? "重新生成后可核对" :
            !string.IsNullOrWhiteSpace(line.Qc.Transcript) ? line.Qc.Transcript :
            line.RawMs == null ? "生成配音后可对照机器回听" : "本句无回听文字，请试听配音";
        Heard.ToolTip = "由配音音频自动识别，仅供核查读法，不代表翻译正确。";
    }

    private bool reading;

    private void ToggleReading(object sender, RoutedEventArgs e)
    {
        if (current == null || !Editable || TimePending && !ReadTime()) return;
        SetReading(!reading);
        if (reading) Lines.Focus();
    }

    private void SetReading(bool value)
    {
        if (reading == value) return;
        reading = value;
        LabelPosition();
        LayoutSearch();
        EditTabs.Visibility = TimeRow.Visibility = ShowIf(!reading);
        ReadingIcon.Content = FindResource(reading ? "Icon.Edit" : "Icon.Book");
        ReadingLabel.Text = reading ? "修订" : "阅读";
        ReadingToggle.SetResourceReference(ForegroundProperty, reading ? "Accent" : "Sub");
        ReadingToggle.ToolTip = reading ? "展开修订区   F8" : "专注阅读，收起修订区   F8";
        LayoutWave();
        LayoutEditTabs();
        RevealAfterLayout();
    }

    private void EditTabChanged(object sender, RoutedEventArgs e) => LayoutEditTabs();

    private void LayoutEditTabs()
    {
        if (EditScroll == null) return;
        bool text = TextTab.IsChecked == true;
        TextPanel.Visibility = ShowIf(text && !reading);
        EditScroll.Visibility = ShowIf(!text && !reading);
        EditScroll.ScrollToHome();
    }

    private void ShowEvidence(object sender, RoutedEventArgs e)
    {
        if (current == null || !Editable || TimePending && !ReadTime()) return;
        SetReading(false);
        VoiceTab.IsChecked = true;
        VoiceTab.Focus();
    }

    // Leave reading context on both sides for keyboard, search and playback.
    // Pointer selection must not move the row out from under a second click.
    private void BringSentenceIntoView(object sender, RequestBringIntoViewEventArgs e)
    {
        if (sender is not ListBoxItem { IsSelected: true, ActualHeight: > 0 } item ||
            e.TargetObject != item || !e.TargetRect.IsEmpty || Mouse.LeftButton == MouseButtonState.Pressed) return;
        double space = Lines.ActualHeight - item.ActualHeight;
        // MakeVisible retries a rectangle until the viewport reaches its
        // requested offset. A fractional pixel is unreachable with layout rounding.
        double scale = System.Windows.Media.VisualTreeHelper.GetDpi(item).DpiScaleY;
        double margin = Math.Floor(Math.Min(132, space / 3) * scale) / scale;
        if (margin < 16) return;
        double y = item.TranslatePoint(new Point(), Lines).Y;
        contextTop = y < margin ? margin : y > space - margin ? space - margin : null;
        e.Handled = true;
        item.BringIntoView(new Rect(0, -margin, 1, item.ActualHeight + 2 * margin));
    }

    private bool anchorSelection = true, revealQueued;
    private double? contextTop;

    private void Anchor(bool follow)
    {
        anchorSelection = follow;
        FollowButton.Visibility = ShowIf(!follow);
    }

    private void ResumeFollow(object sender, RoutedEventArgs e)
    {
        int at = ReviewRow.At(rows, playback?.FramePosition ?? 0);
        var row = at >= 0 && view?.Contains(rows[at]) == true ? rows[at] : current;
        Anchor(true);
        if (row != null) SelectRow(row, follow: true);
    }

    // Remember whether the user left the selected cue in view. By the time
    // wrapping finishes its container may already have been recycled.
    private void TranscriptScrolled(object sender, ScrollChangedEventArgs e)
    {
        if (current == null || expanded) return;
        if (e.ViewportWidthChange != 0 || e.ViewportHeightChange != 0) RevealAfterLayout();
        else if (e.VerticalChange != 0)
        {
            var item = Lines.ItemContainerGenerator.ContainerFromItem(current) as ListBoxItem;
            double y = item?.TranslatePoint(new Point(), Lines).Y ?? double.NaN;
            if (!revealQueued) Anchor(item != null && y < Lines.ActualHeight && y + item.ActualHeight > 0);
            var target = contextTop;
            contextTop = null;
            // Only a completed automatic reveal should snap. Keep pointer and
            // wheel scrolling continuous, including within a very tall cue.
            if (item == null || target == null || Math.Abs(y - target.Value) > 1 ||
                e.OriginalSource is not ScrollViewer scroll || scroll.VerticalOffset >= scroll.ScrollableHeight ||
                Lines.InputHitTest(new Point(10, 1)) is not DependencyObject hit ||
                ItemsControl.ContainerFromElement(Lines, hit) is not ListBoxItem first) return;
            double delta = first.TranslatePoint(new Point(), Lines).Y;
            if (-delta > first.ActualHeight / 2) delta += first.ActualHeight;
            if (Math.Abs(delta) > 1 && Math.Abs(delta) <= Math.Min(y, Lines.ActualHeight - y - item.ActualHeight) / 2)
                scroll.ScrollToVerticalOffset(scroll.VerticalOffset + delta);
        }
    }

    private void RevealAfterLayout()
    {
        // Recycling variable-height rows can change the extent and offset several
        // times in one layout pass. Those changes are not manual navigation.
        if (!anchorSelection || current == null || revealQueued) return;
        revealQueued = true;
        Dispatcher.InvokeAsync(() =>
        {
            revealQueued = false;
            if (Lines.IsVisible && current != null && Lines.SelectedItem == current) Lines.ScrollIntoView(current);
        }, System.Windows.Threading.DispatcherPriority.Background);
    }

    private void SelectLine(object sender, SelectionChangedEventArgs e)
    {
        if (binding) return;
        var row = Lines.SelectedItem as ReviewRow;
        if (!following && row != null && playback?.Playing == true) playback.Pause();
        SetEditor(row);
        if (row != null) Lines.ScrollIntoView(row);
        if (!following && row != null) playback?.Seek(row.Value.Start);
    }

    // The playhead may be previewing a neighbour. Keep the review target
    // visible when its editor is folded, including after manual scrolling.
    private void LabelPosition() =>
        TotalText.Text = reading && current != null ? $"#{current.Number} / {rows.Count}" :
            rows.Count == 0 ? "" : rows.Count + " 句";

    private void RefreshCounts()
    {
        if (!initialized) return;
        int flags = rows.Count(r => r.NeedsReview);
        LabelPosition();
        ReviewFooter.Visibility = ShowIf(rows.Count > 0);
        ReviewTab.Content = $"机器提示 {flags}";
        LabelFilter();
        NextReview.Visibility = ShowIf(flags > 0);
        UpdateCounts();
        EmptyList.Visibility = ShowIf(view?.IsEmpty ?? true);
        Find.IsEnabled = rows.Count > 0;
        bool choosing = rows.Count == 0 && active is { State: "ready", NeedsRecovery: false } &&
            InputTracks.HasItems && !File.Exists(Path.Combine(active.Output, "job.json"));
        TrackPicker.Visibility = ShowIf(choosing);
        PendingArt.Visibility = ShowIf(rows.Count == 0 && !choosing && !SystemParameters.HighContrast);
        if (choosing)
        {
            InputTracks.IsEnabled = !busy;
            InputTracks.SelectedIndex = active!.Media.AudioOrdinal;
            InputTracks.ScrollIntoView(InputTracks.SelectedItem);
        }
        if (active?.NeedsRecovery == true)
        {
            PendingArt.Visibility = Visibility.Collapsed;
            EmptyIcon.Visibility = Visibility.Visible;
            EmptyIcon.Content = FindResource("Icon.Warn");
            EmptyIcon.Foreground = BrushAt("Amber");
            EmptyTitle.Text = "工作稿未载入";
            EmptyInfo.Text = "请检查上方提示或任务详情。载入前不会更新成片。";
            EmptyAction.Visibility = Visibility.Visible;
            EmptyAction.Content = "重新载入";
            return;
        }
        EmptyIcon.Content = FindResource("Icon.Captions");
        EmptyIcon.Foreground = BrushAt("Muted");
        if (rows.Count == 0)
        {
            string goal = active?.Stop switch { "translate" => "双语稿", "align" => "配音预览", _ => "成片" };
            bool resume = active?.State is "failed" or "interrupted";
            EmptyTitle.Text = active?.State switch
            {
                "queued" => "已加入队列",
                "running" => "正在生成" + goal,
                "stopping" => "正在保存进度",
                "failed" => "生成未完成",
                "interrupted" => "生成已停止",
                _ when busy => "正在打开任务",
                _ when choosing => "选定讲解音轨",
                _ when active?.Options.Chinese != null => "中文定稿已选好",
                _ => "准备好翻译这段视频了"
            };
            EmptyInfo.Text = active?.IsBusy == true ? "可预览原片，或切换任务继续校对。" :
                resume ? $"继续生成{goal}时，将复用已校验的片段。" :
                busy ? "正在读取本地工作稿…" :
                choosing ? "播放时可切换，开始生成后锁定音轨。" :
                active?.Options.Chinese != null ?
                "载入已有字幕校对，或从右上角直接生成成片。" : "可以先校对译稿，或从右上角直接生成成片。";
            EmptyAction.Visibility = ShowIf(!busy && active?.IsBusy != true);
            EmptyAction.Content = checkingEngine ? "正在检查引擎" : !Ready ? "准备引擎" : resume ? "继续生成" :
                active?.Options.Chinese != null ? "载入字幕校对" : "先生成译稿";
        }
        else
        {
            EmptyTitle.Text = filter switch
            {
                "review" => "没有待处理的机器提示",
                "marked" => "还没有核对标记",
                "edited" => "还没有修改",
                _ => "没有匹配的句子"
            };
            EmptyInfo.Text = filter switch
            {
                "review" => "机器可能漏掉语义和读音问题。可返回全部字幕，继续人工核对。",
                "marked" => "选中字幕，按 Ctrl + Enter 核对并继续。",
                _ => "在双语校对区选择字幕后可编辑译文和时间。"
            };
            EmptyAction.Visibility = Visibility.Visible;
            EmptyAction.Content = "显示全部";
        }
    }

    private void FilterChanged(object sender, RoutedEventArgs e)
    {
        if (sender is RadioButton { Tag: string key }) filter = key;
        RefreshFilter();
    }

    private void RefreshFilter()
    {
        if (view == null || binding) return;
        var selected = current;
        // Clearing an empty filter must not jump to the beginning of the lesson.
        if (selected == null && playback != null && ReviewRow.At(rows, playback.FramePosition) is int i && i >= 0)
            selected = rows[i];
        view.Refresh();
        if (selected != null && view.Contains(selected)) SelectRow(selected, follow: true);
        else SelectRow(view.Cast<ReviewRow>().FirstOrDefault());
        FindMatches();
        RefreshCounts();
    }

    private void SelectRow(ReviewRow? row, bool follow = false)
    {
        following = follow;
        try
        {
            if (row != null && row == Lines.SelectedItem) Lines.ScrollIntoView(row);
            else Lines.SelectedItem = row;
        }
        finally { following = false; }
    }

    private void SelectTypeface(object sender, RoutedEventArgs e)
    {
        preferences = preferences with { SystemFont = sender == WindowsType };
        App.ApplyFont(preferences.SystemFont);
        LabelFont();
        Track.InvalidateVisual();
        RevealAfterLayout();
    }

    private void LabelFont()
    {
        WindowsType.IsChecked = preferences.SystemFont;
        StudioType.IsChecked = !preferences.SystemFont;
        WindowsType.InputGestureText = SystemFonts.MessageFontFamily.Source;
        ReviewSizeButton.ToolTip = $"界面字体与校对字号   ·   {preferences.ReadingSize}    Ctrl + 滚轮调整，Ctrl + 0 还原";
    }

    private void ChooseReadingSize(object sender, RoutedEventArgs e)
    {
        if (sender is MenuItem { Tag: string tag } && int.TryParse(tag, out int size)) SetReadingSize(size);
    }

    private void ZoomReading(object sender, MouseWheelEventArgs e)
    {
        if (Keyboard.Modifiers != ModifierKeys.Control || rows.Count == 0) return;
        SetReadingSize(preferences.ReadingSize + Math.Sign(e.Delta) * 2);
        e.Handled = true;
    }

    private void SetReadingSize(int requested)
    {
        int size = Math.Clamp(requested, 14, 20);
        if (size % 2 != 0) size = 16;
        preferences = preferences with { ReadingSize = size };
        foreach (var choice in ReviewSizeButton.ContextMenu!.Items.OfType<MenuItem>())
            if (choice.Tag is string tag) choice.IsChecked = tag == size.ToString();
        LabelFont();
        Lines.FontSize = Chinese.FontSize = Spoken.FontSize = size;
        TextBlock.SetLineHeight(Chinese, SentenceView.Leading(size));
        TextBlock.SetLineStackingStrategy(Chinese, LineStackingStrategy.BlockLineHeight);
        LayoutRail();
        EnglishText.FontSize = Heard.FontSize = size - 2;
        // Reserve two lines in each language for the whole viewing session.
        // A soft wrap or a gap in speech must never resize the decoded picture.
        LiveChinese.FontSize = size + 2;
        LiveEnglish.FontSize = size - 1;
        LiveChinese.LineHeight = Math.Ceiling(LiveChinese.FontSize * 1.4);
        LiveEnglish.LineHeight = Math.Ceiling(LiveEnglish.FontSize * 1.4);
        ChineseLane.Height = new GridLength(2 * LiveChinese.LineHeight + 1);
        EnglishLane.Height = new GridLength(2 * LiveEnglish.LineHeight + 1);
        Spoken.LineHeight = SentenceView.Leading(size);
        EnglishText.LineHeight = Heard.LineHeight = SentenceView.Leading(size - 2);
        LayoutReading();
        RevealAfterLayout();
    }

    private void LayoutReading()
    {
        double height = EditorPanel.ActualHeight, width = EditorPanel.ActualWidth;
        bool shortPane = height < 240, narrow = width < 452;
        bool stack = width < 552;
        double side = narrow ? 11 : width < 565 ? 15 : 20;
        EditorPanel.Padding = reading ? new Thickness(side, 11, side, 11) :
            new Thickness(side, shortPane ? 4 : 12, side, shortPane ? 6 : 14);
        Grid.SetRow(TimeRow, stack ? 1 : 0);
        TimeRow.HorizontalAlignment = stack ? HorizontalAlignment.Left : HorizontalAlignment.Right;
        InButton.Visibility = OutButton.Visibility = ShowIf(width >= 366);
        DurationText.Visibility = ShowIf(width >= (stack ? 405 : 646));
        // Reserve the same target when the completed state drops its shortcut.
        // Otherwise the adjacent reading action jumps as the user moves between cues.
        MarkButton.MinWidth = width >= 618 ? 158 : width >= 418 ? 112 : 40;
        MarkText.Visibility = ShowIf(width >= 418);
        MarkKey.Visibility = ShowIf(width >= 618 && current?.Reviewed != true);
        SourceKey.Visibility = DubKey.Visibility = ShowIf(width >= 684);
        Context.Content = width >= 500 ? "连听上下句" : "连听";
        ReadingLabel.Visibility = ShowIf(width >= 548);
        OriginalRow.Margin = new Thickness(12, 0, 8, shortPane ? 2 : 6);
        OriginalRow.Padding = new Thickness(0, shortPane ? 2 : 6, 0, 0);
        TextPanel.Margin = new Thickness(0, shortPane ? 5 : 9, 0, 0);
        ReviewActions.Margin = reading ? default : new Thickness(0, shortPane ? 6 : 10, 0, 0);
        // Keep two whole translation lines. Source and target share one writing
        // surface, but the source must not push the target or the action bar out.
        double available = height - (shortPane ? 105 : 136) - (stack ? 30 : 0)
            - 2 * SentenceView.Leading(Chinese.FontSize);
        int lines = Math.Clamp((int)(available / EnglishText.LineHeight), 1, 6);
        EnglishText.MaxHeight = EnglishText.LineHeight * lines;
        LayoutTranslation();
    }

    private void LayoutTranslation()
    {
        // Constrain the scrolling viewport to whole lines. An interpolated
        // splitter height otherwise leaves the next baseline partially visible.
        double room = Chinese.ActualHeight;
        double line = TextBlock.GetLineHeight(Chinese);
        if (room <= 0 || !double.IsFinite(line)) return;
        double count = Math.Max(1, Math.Floor((room - 4) / line));
        double rest = Math.Max(0, room - count * line - 1);
        double top = Math.Min(8, Math.Floor(rest / 2));
        Chinese.Padding = new Thickness(0, top, 8, rest - top);
    }

    private void UpdateCounts()
    {
        int modified = rows.Count(r => r.Modified);
        EditTab.Content = modified > 0 && Transcript.ActualWidth >= 500 ? $"已修改 {modified}" : "已修改";
        int reviewed = rows.Count(r => r.Reviewed);
        double part = rows.Count == 0 ? 0 : reviewed / (double)rows.Count;
        bool withAudio = document?.Stage is "align" or "mux" && !Dirty;
        ReviewedCount.Text = Transcript.ActualWidth >= 470 ? $"人工核对  {reviewed} / {rows.Count}" :
            $"核对 {reviewed}/{rows.Count}";
        DoneTab.ToolTip = $"本版有 {reviewed} 句已核对。文字、读法或录音改变后需重新核对。";
        Counts.ToolTip = reviewed == rows.Count ? "本版已全部核对" :
            $"下一句未核对   Shift+F4\n{(withAudio ? "核对结果与本版录音关联。" : "生成新录音后需重新核对。")}";
        Counts.IsEnabled = reviewed < rows.Count;
        // Dash lengths are in pen widths. The 15 DIP ring has a 2 DIP stroke.
        CheckedArc.StrokeDashArray = new() { Math.PI * 6.5 * part, 21 };
        CheckedArc.SetResourceReference(System.Windows.Shapes.Shape.StrokeProperty, part == 1 ? "Success" : "ActiveLine");
    }

    private void LabelFilter() => AllTab.Content =
        TranscriptTitle.Visibility == Visibility.Visible ? "全部" : $"全部 {rows.Count}";

    private void LayoutSearch()
    {
        double width = Transcript.ActualWidth;
        bool inline = width >= 680;
        bool tight = width < 460;
        bool searching = Find.Text.Length > 0;
        bool compact = width < 594 && searching;
        // Keep a stable search target with enough space for its result controls.
        Grid.SetRow(FilterBar, inline ? 0 : 1);
        Grid.SetColumnSpan(FilterBar, inline ? 1 : 2);
        Grid.SetColumn(SearchTools, inline ? 1 : 0);
        Grid.SetColumnSpan(SearchTools, inline ? 1 : 2);
        SearchTools.MaxWidth = inline ? 450 : double.PositiveInfinity;
        TranscriptTitle.Visibility = TotalText.Visibility = ShowIf(!inline && !compact);
        LabelFilter();
        FindPlaceholder.Text = inline || width >= 540 ? "查找双语稿或 #序号" : "查找";
        NextLabel.Visibility = ShowIf(inline ? width >= 815 : width >= 565);
        FollowLabel.Visibility = ShowIf(width >= 575 && (!inline || !searching || width >= 800));
        double gap = tight ? 0 : width < 540 || inline ? 4 : 10;
        AllTab.Padding = ReviewTab.Padding = EditTab.Padding = DoneTab.Padding = new Thickness(tight ? 4 : 7, 3, tight ? 4 : 7, 3);
        AllTab.Margin = ReviewTab.Margin = EditTab.Margin = new Thickness(0, 0, gap, 0);
        ReviewSizeButton.Visibility = ShowIf(!compact && !(inline && width < 835 && searching));
        FindBox.Margin = new Thickness(compact ? 0 : tight || inline ? 8 : 18, 0, 0, 0);
        bool low = Transcript.ActualHeight < 510;
        FilterBar.Margin = new Thickness(-6, inline || reading || low ? 0 : 5, 0, 0);
        FilterBar.Height = inline ? 38 : low ? 32 : reading ? 34 : 36;
        double inset = low ? 4 : reading ? 5 : 11;
        ReviewFooter.Padding = low ? new Thickness(8, 1, 7, 1) : new Thickness(12, 4, 10, 4);
        TranscriptHeader.Padding = new Thickness(tight ? 13 : 21, inset, tight ? 10 : 16, inline ? inset : 0);
    }

    private void SearchChanged(object sender, TextChangedEventArgs e)
    {
        LayoutSearch();
        FindMatches();
    }

    // Finding a word never moves the playhead. Only explicit navigation seeks.
    private void FindMatches()
    {
        if (FindTools == null) return;
        var query = Find.Text.Trim();
        FindHint.Visibility = ShowIf(Find.Text.Length == 0);
        FindTools.Visibility = ShowIf(Find.Text.Length != 0);
        hits.Clear();
        foreach (var row in rows)
        {
            bool match = query.Length != 0 && row.Matches(filter, query);
            row.SetHit(match ? query : null);
            if (match) hits.Add(row);
        }
        PreviousHit.IsEnabled = NextHit.IsEnabled = hits.Count > 0;
        ShowHitNumber();
    }

    private void ShowHitNumber()
    {
        if (FindCount == null || Find.Text.Length == 0) return;
        int i = current?.SearchHit == true ? hits.IndexOf(current) : -1;
        FindCount.Text = i >= 0 ? $"{i + 1} / {hits.Count}" : $"{hits.Count} 处";
        FindCount.Foreground = BrushAt(hits.Count == 0 ? "Amber" : "Accent");
    }

    private void GoToMatch(int direction)
    {
        if (hits.Count == 0) { Find.Focus(); return; }
        int index = current?.Index ?? 0;
        var row = direction > 0 ? NextIn(hits, index)!
            : hits.LastOrDefault(r => r.Index < index) ?? hits[^1];
        if (row == current)
        {
            playback?.Pause();
            playback?.Seek(row.Value.Start);
        }
        SelectRow(row);
        var query = Find.Text.Trim();
        if (row.Query != null && !query.StartsWith('#'))
        {
            if (row.English.Contains(query, StringComparison.OrdinalIgnoreCase) ||
                row.Chinese.Contains(query, StringComparison.OrdinalIgnoreCase)) TextTab.IsChecked = true;
            else
            {
                // A match only in the reading or the evidence must be visible
                // after an explicit jump, even when the inspector was folded.
                SetReading(false);
                VoiceTab.IsChecked = true;
            }
        }
    }

    private void SearchForward(object sender, RoutedEventArgs e) => GoToMatch(1);
    private void SearchBack(object sender, RoutedEventArgs e) => GoToMatch(-1);
    private void ClearSearch(object sender, RoutedEventArgs e)
    {
        Find.Clear();
        Find.Focus();
    }
    private void EmptyClick(object sender, RoutedEventArgs e)
    {
        if (rows.Count != 0) AllTab.IsChecked = true;
        else if (active?.NeedsRecovery == true) Reload(sender, e);
        else if (!Ready) EnvironmentMenu(sender, e);
        else if (active?.State is "failed" or "interrupted") Generate(sender, e);
        else TranslateOnly(sender, e);
    }

    private void Step(int direction)
    {
        if (view == null) return;
        if (Lines.Items.Count == 0) return;
        int index = Math.Clamp(Lines.SelectedIndex + direction, 0, Lines.Items.Count - 1);
        SelectRow((ReviewRow)Lines.Items[index]);
    }

    private void Previous(object sender, RoutedEventArgs e) => Step(-1);
    private void Next(object sender, RoutedEventArgs e) => Step(1);
    private void NextIssue(object sender, RoutedEventArgs e) => NextReviewTarget(true);
    private void NextUnchecked(object sender, RoutedEventArgs e) => NextReviewTarget(false);

    private static ReviewRow? NextIn(IEnumerable<ReviewRow> candidates, int index)
    {
        ReviewRow? first = null;
        foreach (var row in candidates)
        {
            if (row.Index > index) return row;
            first ??= row;
        }
        return first;
    }

    private void NextReviewTarget(bool flagged)
    {
        var row = NextIn(rows.Where(r => flagged ? r.NeedsReview : !r.Reviewed), current?.Index ?? 0);
        if (row == null)
        {
            Status.Text = flagged ? "当前没有待复核提示，仍可自行抽查。" : "当前版本的句子均已人工核对。";
            return;
        }
        if (view?.Contains(row) != true) AllTab.IsChecked = true;
        SelectRow(row);
    }

    private void ChineseChanged(object sender, TextChangedEventArgs e)
    {
        if (binding || current == null) return;
        ChangeCue(current.Value with { Text = Chinese.Text }, typing: true);
    }

    private void ChangeCue(Cue cue, bool typing = false, bool record = true)
    {
        if (active == null || current == null || current.Value == cue) return;
        if (record) history.Add(current.Index - 1, current.Value, cue, typing ? Environment.TickCount64 : null);
        UpdateHistory();
        bool wasDirty = current.Dirty;
        bool timeChanged = current.Value.Start != cue.Start || current.Value.End != cue.End;
        current.Change(cue);
        if (Track.IsVisible) Track.InvalidateVisual();
        if (timeChanged) SetTimeText(current);
        if (!current.Dirty) current.Mark(active.Checked.Contains(current.Original.Identity));
        if (Dubbed.IsChecked == true) ShowPreview(false, ReviewPosition);
        if (timeChanged || wasDirty != current.Dirty)
        {
            RefreshLine();
            UpdateControls();
        }
        if (Find.Text.Length > 0) FindMatches();
        Status.Text = Dirty ? "正在编辑    ·    Ctrl+S 保存工作稿" : "工作稿未修改";
        // Wait for a short pause, but don't let continuous typing postpone the
        // checkpoint indefinitely. After two seconds keep the scheduled tick.
        long now = Environment.TickCount64;
        if (!draftTimer.IsEnabled) draftSince = now;
        if (now - draftSince < 2000) draftTimer.Stop();
        draftTimer.Start();
    }

    private void UpdateHistory()
    {
        UndoEdit.IsEnabled = Editable && history.CanUndo;
        RedoEdit.IsEnabled = Editable && history.CanRedo;
    }

    private void HistoryStep(bool redo)
    {
        if (!Editable || history.Step(redo) is not { } edit) return;
        var row = rows[edit.Index];
        if (view?.Contains(row) != true) AllTab.IsChecked = true;
        bool wasTyping = Chinese.IsKeyboardFocusWithin && row == current;
        int caret = Chinese.CaretIndex;
        SelectRow(row);
        ChangeCue(edit.Value, record: false);
        SetEditor(row);
        if (wasTyping) Chinese.CaretIndex = Math.Min(caret, row.Chinese.Length);
        else playback?.Seek(row.Value.Start);
        UpdateHistory();
    }

    private void Undo(object sender, RoutedEventArgs e) => HistoryStep(false);
    private void Redo(object sender, RoutedEventArgs e) => HistoryStep(true);

    private void ApplyBoundary(bool start, int ms)
    {
        if (!Editable || active == null || current == null) return;
        int limit = Timeline.ClampBoundary(rows, current.Index - 1, active.Media.Duration, start, ms);
        var cue = current.Value;
        ChangeCue(start ? cue with { Start = limit } : cue with { End = limit });
        playback?.Seek(start ? limit : Math.Max(cue.Start, limit - 1));
    }

    private void SetIn(object sender, RoutedEventArgs e) => SetAtPlayhead(true);
    private void SetOut(object sender, RoutedEventArgs e) => SetAtPlayhead(false);

    private void SetAtPlayhead(bool start)
    {
        if (!Editable || current == null || active == null || playback == null) return;
        int ms = playback.Position;
        if (ms != Timeline.ClampBoundary(rows, current.Index - 1, active.Media.Duration, start, ms))
        {
            Warn("播放头超出当前句可调整的范围。不能与相邻句重叠。");
            return;
        }
        playback.Pause();
        ApplyBoundary(start, ms);
    }

    private void TimeModified(object sender, TextChangedEventArgs e)
    {
        if (!binding && current != null) UpdateControls();
    }

    private void CommitTime(object sender, KeyboardFocusChangedEventArgs e) => ReadTime();

    private bool ReadTime()
    {
        if (current == null || binding || active == null) return true;
        int i = current.Index - 1;
        int min = i > 0 ? rows[i - 1].Value.End : 0;
        int max = i + 1 < rows.Count ? rows[i + 1].Value.Start : active.Media.Duration;
        if (!Format.TryTime(FromTime.Text, out var from) || !Format.TryTime(ToTime.Text, out var to)
            || from < min || to > max || from >= to)
        {
            SetTimeText(current);
            UpdateControls();
            Warn($"时间未修改。请在 {Format.Clock(min, true)} 至 {Format.Clock(max, true)} 内输入起止时间，起点需早于终点。");
            return false;
        }
        ChangeCue(current.Value with { Start = from, End = to });
        SetTimeText(current);
        return true;
    }

    private void Nudge(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) { e.Handled = true; ReadTime(); return; }
        if (e.Key is not (Key.Up or Key.Down) || sender is not TextBox field || !Format.TryTime(field.Text, out var ms)) return;
        int delta = (e.Key == Key.Up ? 1 : -1) * (Keyboard.Modifiers == ModifierKeys.Shift ? 10 : 100);
        field.Text = Format.Clock(ms + delta, true);
        if (ReadTime() && current != null) playback?.Seek(current.Value.Start);
        e.Handled = true;
    }

    private void Revert(object sender, RoutedEventArgs e)
    {
        if (current == null) return;
        var line = current.Original;
        ChangeCue(new Cue(line.Start, line.End, line.Chinese));
        SetEditor(current);
        SaveDraft();
    }

    private void CheckpointDraft(object? sender, EventArgs e)
    {
        if (!SaveDraft() || active is not { HasDraft: true } p || p.Position == ReviewPosition) return;
        // The manuscript is already safe. Failure to remember the cursor
        // must not invalidate it or prevent a subsequent save.
        int previous = p.Position;
        p.Position = ReviewPosition;
        try { workspace.Save(p); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            p.Position = previous;
            Warn("本地草稿已保留，但未能记住校对位置。" + ex.Message);
        }
    }

    private bool SaveDraft(bool leaving = false)
    {
        draftTimer.Stop();
        if (active == null || document == null || draftSince == null) return true;
        try
        {
            if (Dirty)
            {
                workspace.StoreDraft(active, new Draft(document.Revision, DraftCues));
                Track.InvalidateVisual();
                Status.Text = "草稿已自动保留    ·    Ctrl+S 写入工作稿";
            }
            else if (active.HasDraft)
            {
                workspace.ClearDraft(active);
                UpdateControls();
            }
            draftSince = null;
            return true;
        }
        catch (RecordChanged ex)
        {
            if (leaving)
            {
                if (!Dirty) return true;
                if (!Confirm("草稿在其他位置被修改", "保留磁盘上的草稿，将本窗口的修改另存为独立 SRT 后继续？"))
                    return false;
                try
                {
                    string copy = workspace.CopyDraft(active, new Draft(document.Revision, DraftCues));
                    Inform("本窗口的修改已另存", copy);
                    draftSince = null;
                    return true;
                }
                catch (Exception save) { Warn("另存失败，请保持窗口打开。" + save.Message); return false; }
            }
            Warn("未覆盖外部草稿。切换任务或退出时可以另存本窗口的修改。" + ex.Message, "draft");
            return false;
        }
        catch (Exception ex) { Warn("暂时无法保存草稿。请保持窗口打开。" + ex.Message); return false; }
    }

    private async Task<bool> SaveChanges()
    {
        if (active == null || document == null) return true;
        if (TimePending && !ReadTime()) return false;
        if (!SaveDraft()) return false;
        if (!Dirty) return true;
        if (ReviewRow.Invalid(rows, active.Media.Duration) is int i)
        {
            AllTab.IsChecked = true;
            SelectRow(rows[i]);
            Warn($"第 {i + 1} 句缺少文字、时间重叠或越界。请修正后再保存。");
            return false;
        }
        int count = rows.Count(r => r.Dirty);
        var project = active;
        project.Position = ReviewPosition;
        var doc = await engine.Save(project, document.Revision, "zh", DraftCues);
        try { workspace.ClearDraft(project); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            project.OpenError = "工作稿已写入，未能清理本地草稿。重新载入后核对两份内容。" + ex.Message;
            Bind(null);
            Warn(project.OpenError, "conflict");
            return false;
        }
        project.State = project.Edition(doc);
        project.Error = project.ErrorKind = null;
        Warn(null);
        Bind(doc);
        Status.Text = $"工作稿已保存 {count} 处修改。更新成片后可导出。";
        return true;
    }

    private async void Save(object sender, RoutedEventArgs e) =>
        await Guard(async () => { await SaveChanges(); });

    private async void EditEnglish(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (current == null || active == null || document == null || !await SaveChanges() || current == null) return;
        int[] indices = current.Original.Sources;
        if (indices.Length == 0) return;
        var cues = document.English.ToArray();
        if (!Dialogs.English(this, cues, indices)) return;
        active.Position = ReviewPosition;
        var doc = await engine.Save(active, document.Revision, "en", cues);
        active.State = active.Edition(doc);
        active.Error = active.ErrorKind = null;
        Warn(null);
        Bind(doc);
        Status.Text = "英文稿已保存。更新时自动重译相关语段，人工校订将保留。";
    });

    private async void EditSpoken(object sender, RoutedEventArgs e) => await Guard(async () =>
    {
        if (active == null || document == null || current == null || !await SaveChanges() || current == null) return;
        var reading = Dialogs.Reading(this, current.Original);
        if (reading == null || reading == current.Original.Spoken) return;
        active.Position = ReviewPosition;
        var doc = await engine.SaveSpoken(active, document.Revision, current.Index, reading);
        active.State = active.Edition(doc);
        active.Error = active.ErrorKind = null;
        Warn(null);
        Bind(doc);
        Status.Text = "已保存本句读法，画面字幕保持不变。更新成片后可回听。";
    });

    private async void Mark(object sender, RoutedEventArgs e) => await ReviewLine(toggle: true);

    internal async Task ReviewLine(bool toggle = false)
    {
        bool editing = Chinese.IsKeyboardFocusWithin;
        await Guard(async () =>
        {
            if (current == null || active == null || !await SaveChanges() || current == null) return;
            var row = current;
            // Ctrl+Enter always advances. Only an explicit click can undo approval.
            bool mark = !toggle || !row.Reviewed;
            if (mark != row.Reviewed)
            {
                string id = row.Original.Identity;
                if (mark) active.Checked.Add(id);
                else active.Checked.Remove(id);
                try { workspace.Save(active); }
                catch
                {
                    if (mark) active.Checked.Remove(id);
                    else active.Checked.Add(id);
                    throw;
                }
                row.Mark(mark);
                RefreshLine();
                RefreshCounts();
                Track.InvalidateVisual();
            }
            // In the reviewed filter Ctrl+Enter is navigation. Elsewhere
            // already approved cues must not interrupt a continuous pass.
            if (mark && view != null)
            {
                var pending = view.Cast<ReviewRow>().Where(r => filter == "marked" || !r.Reviewed);
                if (NextIn(pending, row.Index) is { } next) SelectRow(next);
            }
            if (filter is "marked" or "review") RefreshFilter();
            Status.Text = mark ? $"已核对第 {row.Index} 句" : $"已撤销第 {row.Index} 句的核对标记";
        });
        if (editing && Chinese.IsEnabled && Chinese.IsVisible) Chinese.Focus();
    }
}
