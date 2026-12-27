using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;

namespace LectureDub;

public partial class MainWindow
{
    private void ShowPreview(bool chinese, int position)
    {
        if (active == null || closing) return;
        chinese &= CanHear;
        changingAudio = true;
        Dubbed.IsChecked = chinese;
        Original.IsChecked = !chinese;
        changingAudio = false;
        bool mixed = chinese && document?.Stage == "mux";
        string source = mixed ? System.IO.Path.Combine(active.Output, "dubbed.mp4") : active.Input;
        string? voice = chinese && !mixed ? System.IO.Path.Combine(active.Output, ".cache", "mandarin.wav") : null;
        PreviewInfo.Text = mixed ? "成片" : chinese ? "未混音" : "";
        try
        {
            if (playback == null)
            {
                playback = new Playback(Video, (int)Sound.Value);
                playback.Failed += message =>
                {
                    Video.Visibility = Visibility.Hidden;
                    PlayerInfo.Text = message;
                    Warn(message);
                };
                playback.PlayingChanged += playing => PlayButton.Content = playing ? "\uE769" : "\uE768";
                playback.Moved += TrackPosition;
            }
            playback.Pause();
            Video.Visibility = Visibility.Visible;
            playback.Show(source,position,active.Media.Duration,mixed ? 0 : active.Media.VideoShiftUs,
                voice, active.Media.AudioStreams);
        }
        catch (Exception ex)
        {
            Video.Visibility = Visibility.Hidden;
            Warn("预览无法启动。"+ex.Message);
        }
    }

    private void TrackPosition(int ms)
    {
        PlayTime.Text = Format.Clock(ms, true);
        if (!Track.IsMouseCaptured) Track.Move(ms);
        if (playback?.Playing != true || playback.Auditioning || binding || Chinese.IsKeyboardFocusWithin ||
            FromTime.IsKeyboardFocusWithin || ToTime.IsKeyboardFocusWithin) return;
        int i = ReviewRow.At(rows, ms);
        if (i >= 0 && rows[i] != current && view?.Contains(rows[i]) == true)
            SelectRow(rows[i], follow: true);
    }

    private void SeekTo(int ms)
    {
        if (playback == null) return;
        int i = ReviewRow.At(rows,ms);
        if (i >= 0)
        {
            if (view?.Contains(rows[i]) != true) ShowAll();
            SelectRow(rows[i], follow:true);
        }
        playback.Seek(ms);
    }

    private void SwitchAudio(object sender, RoutedEventArgs e)
    {
        if (!initialized || binding || changingAudio || playback == null) return;
        bool play = playback.Playing;
        int ms = playback.Position;
        ShowPreview(sender == Dubbed, ms);
        if (play) playback.Play(ms);
    }

    private void PlayPause(object sender, RoutedEventArgs e)
    {
        if (playback == null || active == null) return;
        if (playback.Playing) playback.Pause();
        else playback.Play(playback.Position >= active.Media.Duration - 40 ? 0 : playback.Position);
    }

    private void Segment(bool chinese)
    {
        if (active == null || current == null || playback == null || chinese && !CanHear) return;
        var row = current;
        int i = row.Index - 1;
        int left = i, right = i;
        if (Context.IsChecked == true)
        {
            if (i > 0 && row.Value.Start - rows[i-1].Value.End <= 1350) left--;
            if (i+1 < rows.Count && rows[i+1].Value.Start - row.Value.End <= 1350) right++;
        }
        int from = rows[left].Value.Start;
        int to = Math.Max(rows[right].Value.End, chinese ? rows[right].Original.SpeechEnd ?? 0 : 0);
        if (Dubbed.IsChecked != chinese) ShowPreview(chinese, from);
        playback.Play(from,to);
    }

    private void PlayOriginal(object sender, RoutedEventArgs e) => Segment(false);
    private void PlayChinese(object sender, RoutedEventArgs e) => Segment(true);
    private void ListenSelected(object sender, MouseButtonEventArgs e) => Segment(Dubbed.IsChecked == true);

    private void Loop(object sender, RoutedEventArgs e)
    {
        if (playback == null) return;
        playback.Loop = !playback.Loop;
        LoopButton.Foreground = BrushAt(playback.Loop ? "Accent" : "Sub");
        LoopButton.Background = playback.Loop ? BrushAt("AccentDark") : System.Windows.Media.Brushes.Transparent;
        if (playback.Loop && current != null) Segment(Dubbed.IsChecked == true);
    }

    private void Rate(object sender, RoutedEventArgs e)
    {
        rateIndex = (rateIndex+1) % rates.Length;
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
        if (MuteButton != null) MuteButton.Content = e.NewValue < 1 ? "\uE74F" : "\uE767";
    }

    private void ZoomOut(object sender, RoutedEventArgs e) => Track.Zoom(.5);
    private void Fit(object sender, RoutedEventArgs e) => Track.Zoom(.0001);
    private void ZoomIn(object sender, RoutedEventArgs e) => Track.Zoom(2);

    private void OnKeyDown(object sender, KeyEventArgs e)
    {
        if (!initialized || busy || e.Handled) return;
        Key key = e.Key == Key.System ? e.SystemKey : e.Key;
        bool edit = Keyboard.FocusedElement is TextBoxBase;
        if (key == Key.F1) Shortcuts(sender,e);
        else if (key == Key.O && Keyboard.Modifiers == ModifierKeys.Control && Ready) Import(sender,e);
        else if (active == null) return;
        else if (Keyboard.Modifiers == ModifierKeys.Control)
        {
            switch (key)
            {
                case Key.S when SaveButton.IsEnabled: Save(sender, e); break;
                case Key.E when ExportButton.IsEnabled: Export(sender, e); break;
                case Key.F: Find.Focus(); Find.SelectAll(); break;
                case Key.Enter when Editable: Mark(sender,e); break;
                case Key.R when Editable: EditSpoken(sender,e); break;
                case Key.D1: Segment(false); break;
                case Key.D2: Segment(true); break;
                default: return;
            }
        }
        else if (Keyboard.Modifiers == ModifierKeys.Alt && key == Key.Up) Step(-1);
        else if (Keyboard.Modifiers == ModifierKeys.Alt && key == Key.Down) Step(1);
        else if (key == Key.F4 && Keyboard.Modifiers == ModifierKeys.None) NextIssue(sender,e);
        else if (key == Key.F2 && Editable) { Chinese.Focus(); Chinese.SelectAll(); }
        else if (key == Key.Escape)
        {
            playback?.Pause();
            if (Find.IsKeyboardFocusWithin) Find.Clear();
            Lines.Focus();
        }
        else if (!edit && key == Key.Space && Keyboard.FocusedElement is not ButtonBase) PlayPause(sender,e);
        else if (!edit && key == Key.L) Loop(sender,e);
        else return;
        e.Handled = true;
    }
}
