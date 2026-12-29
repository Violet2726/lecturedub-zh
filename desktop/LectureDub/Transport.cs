using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;

namespace LectureDub;

public partial class MainWindow
{
    private bool expanded;

    private void ExpandPreview(object sender, RoutedEventArgs e) => SetExpanded(!expanded);

    private void SetExpanded(bool value)
    {
        if (expanded == value) return;
        expanded = value;
        overlayOpen = false;
        LayoutRail();
        LayoutWave();
        HeaderActions.Visibility = ShowIf(!expanded && active != null);
        ProjectFlag.Visibility = ShowIf(!expanded && ActualWidth >= 1120 && active?.IsBusy != true);
        ExitPreview.Visibility = ShowIf(expanded);
        LayoutPreview();
        // Keep the same native video window and the user's splitter positions.
        Grid.SetColumn(ViewingPane, expanded ? 0 : 2);
        Grid.SetColumnSpan(ViewingPane, expanded ? 3 : 1);
        ExpandButton.Content = FindResource(expanded ? "Icon.Shrink" : "Icon.Expand");
        ExpandButton.ToolTip = expanded ? "返回校对   Esc" : "放大预览   F11";
        ShowCaption(playback?.FramePosition ?? 0);
        if (expanded) SeekBar.Focus();
        else if (current != null && anchorSelection)
        {
            Lines.Focus();
            Lines.ScrollIntoView(current);
        }
    }

    private void LayoutPreview()
    {
        bool hasLines = rows.Count != 0;
        Transcript.Visibility = ShowIf(!expanded);
        TranscriptHeader.Visibility = EmptyIcon.Visibility = AudioChoice.Visibility =
            LoopButton.Visibility = ShowIf(hasLines);
        TranscriptWidth.MaxWidth = hasLines ? double.PositiveInfinity : 376;
        TranscriptSplit.Visibility = EditorPanel.Visibility = ShowIf(hasLines && !expanded);
        History.Visibility = ShowIf(hasLines && !expanded);
        TaskArrow.Visibility = ShowIf(!expanded);
        TaskButton.IsHitTestVisible = TaskButton.Focusable = !expanded;
        UpdateViewingPane();
    }

    private bool Burned => Dubbed.IsChecked == true && document?.Stage == "mux" && active?.Options.Subtitles == "bilingual";

    private int ShowCaption(int ms)
    {
        bool show = expanded && rows.Count > 0 && !Burned;
        int index = ReviewRow.At(rows, ms);
        // A requested time can precede the decoded picture by several frames.
        // Don't describe the previous still as the newly selected sentence.
        bool pending = frameRequest != null;
        var kind = pending ? "定位" : playback?.HoldingEnd == true ? "句尾" :
            Dubbed.IsChecked != true ? "原片" : document?.Stage == "mux" ? "成片" : "人声";
        PreviewInfo.Text = rows.Count == 0 ? "" : index >= 0 ? $"{kind} #{rows[index].Number}" :
            pending ? "定位中" : "句间";
        LiveCaptions.Visibility = ShowIf(show);
        if (show)
        {
            // This separate lane is the requested manuscript position, not a
            // claim about subtitles burnt into the picture.
            LiveChinese.Text = index >= 0 ? rows[index].Chinese : "";
            LiveEnglish.Text = index >= 0 ? rows[index].English : "";
        }
        return index;
    }

    private CancellationTokenSource? frameRequest;

    private void CancelFrame()
    {
        var prior = frameRequest;
        frameRequest = null;
        prior?.Cancel();
        StartPreview.Visibility = Visibility.Collapsed;
    }

    private void PreparePreview()
    {
        CancelFrame();
        Video.Visibility = Visibility.Hidden;
        PreviewPoster.Source = active?.Poster;
        PreviewPoster.Opacity = .45;
        PreviewLoading.Visibility = Visibility.Visible;
        PlayerInfo.Text = "";
    }

    private void LiveVideo()
    {
        CancelFrame();
        PreviewPoster.Source = null;
        PreviewLoading.Visibility = Visibility.Collapsed;
        Video.Visibility = Visibility.Visible;
        ShowCaption(playback?.FramePosition ?? 0);
    }

    private async void PresentStill(string file, int ms)
    {
        CancelFrame();
        using var request = frameRequest = new CancellationTokenSource(TimeSpan.FromSeconds(6));
        var dpi = System.Windows.Media.VisualTreeHelper.GetDpi(this);
        int width = (int)Math.Clamp(ActualWidth * dpi.DpiScaleX, 640, 3840);
        int height = (int)Math.Clamp(ActualHeight * dpi.DpiScaleY, 360, 2160);
        // Burned subtitles use centiseconds. Sample past the rounding boundary.
        if (Burned && current is { Value: var cue } && ms == cue.Start)
            ms = Math.Min(ms + 5, cue.End - 1);
        try
        {
            // Skip intermediate requests during keyboard repeats, drags and play.
            await Task.Delay(90, request.Token);
            if (frameRequest != request) return;
            playback?.CommitSeek();
            PreviewLoading.Visibility = Visibility.Visible;
            var image = await engine.Still(file, ms, width, height, request.Token);
            if (frameRequest != request) return;
            if (image != null)
            {
                Video.Visibility = Visibility.Hidden;
                PreviewPoster.Source = image;
                PreviewPoster.Opacity = 1;
                StartPreview.Visibility = ShowIf(rows.Count == 0 && playback?.Position == 0);
                PreviewLoading.Visibility = Visibility.Collapsed;
                frameRequest = null;
                ShowCaption(playback?.FramePosition ?? 0);
                return;
            }
        }
        catch (Exception ex) when (ex is OperationCanceledException or System.IO.IOException or
            System.ComponentModel.Win32Exception or NotSupportedException or InvalidOperationException or FormatException)
        {
            if (frameRequest != request) return;
        }
        LiveVideo();
        Status.Text = "当前为播放器近似画面，可播放确认位置";
    }

    private void ShowPreview(bool chinese, int position, int? hold = null)
    {
        if (active == null || closing) return;
        chinese &= CanHear;
        if (!chinese && (sourceLease == null ||
            !string.Equals(sourceLease.Name, active.Input, StringComparison.OrdinalIgnoreCase)))
        {
            playback?.Close();
            CancelFrame();
            Video.Visibility = Visibility.Hidden;
            PreviewPoster.Source = null;
            Warn("原片已移动或尚未通过核对，请重新定位。", "source");
            return;
        }
        changingAudio = true;
        Dubbed.IsChecked = chinese;
        Original.IsChecked = !chinese;
        changingAudio = false;
        bool mixed = chinese && document?.Stage == "mux";
        string source = !chinese ? active.Input : mixed ? System.IO.Path.Combine(active.Output, "dubbed.mp4")
            : System.IO.Path.Combine(active.Output, ".cache", "preview.mkv");
        try
        {
            if (playback == null)
            {
                playback = new Playback(Video, (int)Sound.Value);
                playback.StillRequested += PresentStill;
                playback.Failed += message =>
                {
                    Video.Visibility = Visibility.Hidden;
                    CancelFrame();
                    PreviewLoading.Visibility = Visibility.Collapsed;
                    PreviewPoster.Source = null;
                    PlayerInfo.Text = message;
                    Warn(message, Original.IsChecked == true ? "preview" : null);
                };
                playback.PlayingChanged += playing =>
                {
                    if (playing) LiveVideo();
                    ShowAudition();
                    PlayButton.Content = FindResource(playing ? "Icon.Pause" : "Icon.Play");
                };
                playback.LoopChanged += enabled =>
                {
                    if (enabled) LoopButton.SetResourceReference(BackgroundProperty, "Brand");
                    else LoopButton.ClearValue(BackgroundProperty);
                    LoopButton.ToolTip = enabled ? "关闭循环   L" : "循环当前句   L";
                };
                playback.Moved += TrackPosition;
            }
            playback.Pause();
            PreparePreview();
            playback.Show(source, position, active.Media.Duration, chinese ? 0 : active.Media.VideoShiftUs,
                hold, chinese ? 0 : active.Media.AudioOrdinal);
        }
        catch (Exception ex)
        {
            playback?.Close();
            Video.Visibility = Visibility.Hidden;
            CancelFrame();
            PreviewLoading.Visibility = Visibility.Collapsed;
            PreviewPoster.Source = null;
            Warn("预览无法启动。" + ex.Message);
        }
    }

    private void StartJump(object sender, RoutedEventArgs e)
    {
        if (playback == null || active == null || busy) return;
        playback.Pause();
        JumpHint.Content = "输入分:秒或时:分:秒，可带毫秒。Enter 定位，Esc 取消。";
        JumpTime.Text = PlayTime.Text;
        PositionGroup.Visibility = Visibility.Collapsed;
        JumpTime.Visibility = Visibility.Visible;
        JumpTime.Focus();
        JumpTime.SelectAll();
    }

    private void EndJump(object sender, KeyboardFocusChangedEventArgs e)
    {
        JumpHint.IsOpen = false;
        PositionGroup.Visibility = Visibility.Visible;
        JumpTime.Visibility = Visibility.Collapsed;
    }

    private void Jump(bool commit)
    {
        if (commit && active != null)
        {
            if (!Format.TryTime(JumpTime.Text, out int ms) || ms >= active.Media.Duration)
            {
                JumpHint.Content = $"请输入早于 {Format.Clock(active.Media.Duration, true)} 的时间，例如 00:12.500";
                JumpHint.IsOpen = true;
                JumpTime.SelectAll();
                return;
            }
            SeekTo(ms);
        }
        SeekBar.Focus();
    }

    private bool syncingPosition, resumeScrub;

    private void SetSeekRange(int duration, int position)
    {
        syncingPosition = true;
        SeekBar.Maximum = Math.Max(1, duration);
        SeekBar.Value = position;
        syncingPosition = false;
    }

    private void Scrub(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (syncingPosition || binding || playback == null) return;
        int ms = (int)Math.Round(e.NewValue);
        if (!SeekBar.IsMouseCaptured) SeekTo(ms); // Keyboard or accessibility command.
        else
        {
            PlayTime.Text = Format.Clock(ms, true);
            Track.Move(ms);
        }
    }

    private void StartScrub(object sender, MouseButtonEventArgs e)
    {
        if (playback == null || !SeekBar.CaptureMouse()) return;
        SeekBar.Focus();
        resumeScrub = playback.Playing;
        playback.Pause();
        MoveScrub(sender, e);
        e.Handled = true;
    }

    private void MoveScrub(object sender, MouseEventArgs e)
    {
        double x = e.GetPosition(SeekBar).X;
        double ratio = Math.Clamp((x - 5) / Math.Max(1, SeekBar.ActualWidth - 10), 0, 1);
        double target = ratio * SeekBar.Maximum;
        SeekHint.HorizontalOffset = Math.Clamp(x - 46, 0, Math.Max(0, SeekBar.ActualWidth - 92));
        SeekHint.VerticalOffset = -36;
        SeekHint.Content = Format.Clock((int)Math.Round(target), true);
        if (!SeekBar.IsMouseCaptured) return;
        SeekBar.Value = target;
        e.Handled = true;
    }

    private void EndScrub(object sender, MouseButtonEventArgs e)
    {
        if (!SeekBar.IsMouseCaptured) return;
        MoveScrub(sender, e);
        int target = (int)Math.Round(SeekBar.Value);
        bool resume = resumeScrub;
        SeekBar.ReleaseMouseCapture();
        SeekTo(target);
        if (resume) playback?.Play();
        e.Handled = true;
    }

    private void LostScrub(object sender, MouseEventArgs e)
    {
        resumeScrub = false;
        if (playback != null) TrackPosition(playback.Position);
    }

    private void TrackPosition(int ms)
    {
        if (SeekBar.IsMouseCaptured) return;
        syncingPosition = true;
        SeekBar.Value = ms;
        syncingPosition = false;
        PlayTime.Text = Format.Clock(ms, true);
        int i = ShowCaption(playback?.FramePosition ?? ms);
        if (!Track.IsMouseCaptured) Track.Move(ms);
        if (playback?.Playing != true || playback.Auditioning || !anchorSelection || binding || busy || Chinese.IsKeyboardFocusWithin ||
            FromTime.IsKeyboardFocusWithin || ToTime.IsKeyboardFocusWithin) return;
        if (i >= 0 && rows[i] != current && view?.Contains(rows[i]) == true)
            SelectRow(rows[i], follow: true);
    }

    private void SeekTo(int ms)
    {
        if (playback == null) return;
        int i = ReviewRow.At(rows, ms);
        if (i >= 0)
        {
            Anchor(true);
            if (view?.Contains(rows[i]) != true) AllTab.IsChecked = true;
            SelectRow(rows[i], follow: true);
        }
        playback.Seek(ms);
    }

    private void SwitchAudio(object sender, RoutedEventArgs e)
    {
        if (!initialized || binding || changingAudio || playback == null) return;
        bool play = playback.Playing;
        int ms = playback.Position;
        ShowPreview(sender == Dubbed, ms, playback.HoldingEnd ? playback.FramePosition : null);
        if (play) playback.Play(ms);
    }

    private void PlayPause(object sender, RoutedEventArgs e)
    {
        if (playback == null || active == null) return;
        if (playback.Playing) playback.Pause();
        else playback.Play(playback.Position >= active.Media.Duration - 40 ? 0 : null);
    }

    private void Segment(bool chinese, bool repeat = false)
    {
        if (active == null || current == null || playback == null || chinese && !CanHear) return;
        var row = current;
        int i = row.Index - 1;
        int left = i, right = i;
        if (Context.IsChecked == true)
        {
            if (i > 0 && row.Value.Start - rows[i - 1].Value.End <= 1350) left--;
            if (i + 1 < rows.Count && rows[i + 1].Value.Start - row.Value.End <= 1350) right++;
        }
        int from = rows[left].Value.Start;
        int to = Math.Max(rows[right].Value.End, chinese ? rows[right].Original.SpeechEnd ?? 0 : 0);
        repeat |= playback.Loop;
        if (Dubbed.IsChecked != chinese) ShowPreview(chinese, from);
        playback.Play(from, (to, rows[right].Value), repeat);
        ShowAudition();
    }

    private void ShowAudition()
    {
        bool activeRange = playback is { Playing: true, Auditioning: true };
        void Highlight(Button button, bool on)
        {
            if (on)
            {
                button.SetResourceReference(BackgroundProperty, "Selection");
                button.SetResourceReference(ForegroundProperty, "Accent");
            }
            else
            {
                button.ClearValue(BackgroundProperty);
                button.ClearValue(ForegroundProperty);
            }
        }
        Highlight(PlayDub, activeRange && Dubbed.IsChecked == true);
        Highlight(PlaySource, activeRange && Original.IsChecked == true);
    }

    private void PlayOriginal(object sender, RoutedEventArgs e) => Segment(false);
    private void PlayChinese(object sender, RoutedEventArgs e) => Segment(true);
    private void ListenSelected(object sender, MouseButtonEventArgs e) => Segment(Dubbed.IsChecked == true);

    private void Loop(object sender, RoutedEventArgs e)
    {
        if (playback == null || current == null) return;
        if (playback.Loop) playback.Loop = false;
        else Segment(Dubbed.IsChecked == true, repeat: true);
    }

    private void Rate(object sender, RoutedEventArgs e)
    {
        rateIndex = (rateIndex + 1) % rates.Length;
        playback?.SetRate(rates[rateIndex]);
        RateButton.Content = $"{rates[rateIndex]:0.##}×";
    }

    private void Mute(object sender, RoutedEventArgs e)
    {
        if (Sound.Value < 1) Sound.Value = Math.Max(1, storedVolume);
        else { storedVolume = (int)Sound.Value; Sound.Value = 0; }
    }

    private void VolumeChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        playback?.SetVolume((int)e.NewValue);
        ((Slider)sender).ToolTip = $"音量 {e.NewValue:0}%";
        MuteButton.Content = FindResource(e.NewValue < 1 ? "Icon.Mute" : "Icon.Speaker");
        MuteButton.ToolTip = e.NewValue < 1 ? "恢复音量" : "静音";
    }

    private void ZoomOut(object sender, RoutedEventArgs e) => Track.Zoom(.5);
    private void Fit(object sender, RoutedEventArgs e) => Track.Zoom(.0001);
    private void FocusCue(object sender, RoutedEventArgs e) => Track.FocusSelection();
    private void ZoomIn(object sender, RoutedEventArgs e) => Track.Zoom(2);

    private void CycleFocus(bool backwards)
    {
        // Skip collapsed panels and keep focus inside the current workspace.
        FrameworkElement manuscript = InputTracks.IsVisible ? InputTracks : AllTab.IsVisible ? AllTab : EmptyAction;
        if (Lines.HasItems)
            manuscript = Lines.ItemContainerGenerator.ContainerFromItem(current) as ListBoxItem ?? (FrameworkElement)Lines;
        (FrameworkElement panel, FrameworkElement target)[] stops =
        [
            (RailPanel, Projects),
            (Transcript, manuscript),
            (VideoPanel, PlayButton),
            (EditorPanel, reading ? PlaySource : TextTab.IsChecked == true ? Chinese : VoiceTab),
            (WavePanel, Track)
        ];
        int at = Array.FindIndex(stops, stop => stop.panel.IsKeyboardFocusWithin);
        if (at < 0 && backwards) at = 0;
        for (int n = 0; n < stops.Length; n++)
        {
            at = (at + (backwards ? -1 : 1) + stops.Length) % stops.Length;
            var target = stops[at].target;
            if (target.IsVisible && target.IsEnabled && target.Focus()) return;
        }
    }

    private void OnKeyDown(object sender, KeyEventArgs e)
    {
        if (!initialized || busy || e.Handled) return;
        Key key = e.Key == Key.System ? e.SystemKey : e.Key;
        bool edit = Keyboard.FocusedElement is TextBoxBase;
        if (JumpTime.IsKeyboardFocusWithin)
        {
            if (key is Key.Enter or Key.Escape)
            {
                Jump(key == Key.Enter);
                e.Handled = true;
            }
            return;
        }
        if (TaskFind.IsKeyboardFocusWithin && key is not (Key.F1 or Key.F6) &&
            !(key is Key.B or Key.O && Keyboard.Modifiers == ModifierKeys.Control))
        {
            if (key == Key.Enter) OpenFirstResult();
            else if (key == Key.Escape && TaskFind.Text.Length > 0) TaskFind.Clear();
            else if (key == Key.Escape)
            {
                ToggleLibrary(sender, e);
                LibraryButton.Focus();
            }
            else if (key == Key.F && Keyboard.Modifiers == ModifierKeys.Control) TaskFind.SelectAll();
            else return;
            e.Handled = true;
            return;
        }
        if (key == Key.Escape && SeekBar.IsMouseCaptured)
        {
            bool resume = resumeScrub;
            SeekBar.ReleaseMouseCapture();
            if (resume) playback?.Play();
            e.Handled = true;
            return;
        }
        if (key == Key.Escape && Track.IsMouseCaptured)
        {
            Track.CancelGesture();
            e.Handled = true;
            return;
        }
        if (TimePending && (key is Key.F3 or Key.F4 ||
            Keyboard.Modifiers == ModifierKeys.Alt && key is Key.Up or Key.Down ||
            Keyboard.Modifiers == ModifierKeys.Control && key is Key.Enter or Key.S or Key.R or Key.G or Key.D1 or Key.D2))
        {
            if (!ReadTime()) { e.Handled = true; return; }
        }
        if (overlayOpen && (key is Key.F2 or Key.F3 or Key.F4 or Key.F8 or Key.F11 ||
            Keyboard.Modifiers == ModifierKeys.Control && key == Key.F)) DismissLibrary();
        if (key == Key.F1) Shortcuts(sender, e);
        else if (key == Key.O && Keyboard.Modifiers == ModifierKeys.Control && Ready) Import(sender, e);
        else if (key == Key.B && Keyboard.Modifiers == ModifierKeys.Control) ToggleLibrary(sender, e);
        else if (overlayOpen && key == Key.Escape) DismissLibrary();
        else if (active == null) return;
        else if (rows.Count > 0 && Keyboard.Modifiers is ModifierKeys.Control or (ModifierKeys.Control | ModifierKeys.Shift)
            && key is Key.OemPlus or Key.Add or Key.OemMinus or Key.Subtract or Key.D0 or Key.NumPad0)
            SetReadingSize(key is Key.D0 or Key.NumPad0 ? 16 :
                preferences.ReadingSize + (key is Key.Add or Key.OemPlus ? 2 : -2));
        else if (key == Key.F6 && Keyboard.Modifiers is ModifierKeys.None or ModifierKeys.Shift)
            CycleFocus(Keyboard.Modifiers == ModifierKeys.Shift);
        else if ((key == Key.F3 || key == Key.Enter && Find.IsKeyboardFocusWithin)
            && Keyboard.Modifiers is ModifierKeys.None or ModifierKeys.Shift)
        {
            SetExpanded(false);
            GoToMatch(Keyboard.Modifiers == ModifierKeys.Shift ? -1 : 1);
        }
        else if (key == Key.T && Keyboard.Modifiers == ModifierKeys.Control && WaveToggle.IsEnabled) ToggleWave(sender, e);
        else if (key == Key.F11 && Keyboard.Modifiers == ModifierKeys.None) SetExpanded(!expanded);
        else if (expanded && key == Key.Escape) SetExpanded(false);
        else if (Keyboard.Modifiers == ModifierKeys.Control)
        {
            switch (key)
            {
                case Key.S when SaveButton.IsEnabled: Save(sender, e); break;
                case Key.Z when !edit || Chinese.IsKeyboardFocusWithin: HistoryStep(false); break;
                case Key.Y when !edit || Chinese.IsKeyboardFocusWithin: HistoryStep(true); break;
                case Key.E when ExportButton.IsEnabled: Export(sender, e); break;
                case Key.F when rows.Count > 0: SetExpanded(false); Find.Focus(); Find.SelectAll(); break;
                case Key.G: StartJump(sender, e); break;
                case Key.Enter when Editable: _ = ReviewLine(); break;
                case Key.R when Editable: EditSpoken(sender, e); break;
                case Key.D1: Segment(false); break;
                case Key.D2: Segment(true); break;
                default: return;
            }
        }
        else if (Keyboard.Modifiers == ModifierKeys.Alt && key == Key.Up) Step(-1);
        else if (Keyboard.Modifiers == ModifierKeys.Alt && key == Key.Down) Step(1);
        else if (key == Key.F4 && Keyboard.Modifiers is ModifierKeys.None or ModifierKeys.Shift && rows.Count > 0)
        {
            SetExpanded(false);
            NextReviewTarget(Keyboard.Modifiers == ModifierKeys.None);
        }
        else if (key == Key.F8 && Keyboard.Modifiers == ModifierKeys.None && current != null)
        {
            SetExpanded(false);
            ToggleReading(sender, e);
        }
        else if (key == Key.F2 && Editable && current != null)
        {
            SetExpanded(false);
            SetReading(false);
            TextTab.IsChecked = true;
            Chinese.Focus();
            Chinese.SelectAll();
        }
        else if (key == Key.Escape)
        {
            playback?.Pause();
            if (Find.IsKeyboardFocusWithin) Find.Clear();
            Lines.Focus();
        }
        else if (!edit && key == Key.Space && Keyboard.FocusedElement is not ButtonBase) PlayPause(sender, e);
        else if (!edit && key == Key.L) Loop(sender, e);
        else if (!edit && key == Key.Z) Track.FocusSelection();
        else if (!edit && key is Key.I or Key.O && current != null && playback != null && Editable)
        {
            SetAtPlayhead(key == Key.I);
        }
        else return;
        e.Handled = true;
    }
}
