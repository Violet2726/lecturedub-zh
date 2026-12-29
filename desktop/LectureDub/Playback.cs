using LibVLCSharp.Shared;
using LibVLCSharp.WPF;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using MediaPlayer = LibVLCSharp.Shared.MediaPlayer;

namespace LectureDub;

/// <summary>Only the dispatcher touches the player. Never re-enter VLC from native callbacks.</summary>
internal sealed class Playback : IDisposable
{
    private readonly Grid viewport;
    private readonly LibVLC vlc;
    private VideoView active;
    private VideoView? idle;
    private MediaPlayer Player => active.MediaPlayer!;
    private readonly DispatcherTimer timer = new(DispatcherPriority.Background) { Interval = TimeSpan.FromMilliseconds(40) };
    private readonly Stopwatch clock = new();
    private string? file, lastSource;
    private int shift, length, volume, frameMs, audioOrdinal;
    private (int Start, int End, Cue Last)? range;
    private int? heldPicture;
    private bool loading, seekPending, selectingAudio;
    private long lastNative;
    private float rate = 1;
    public int Position { get; private set; }
    public int FramePosition => heldPicture ?? Position;
    public bool HoldingEnd => heldPicture.HasValue;
    public bool Playing { get; private set; }
    private bool loop;
    public bool Loop
    {
        get => loop;
        set
        {
            if (loop == value) return;
            loop = value;
            LoopChanged?.Invoke(value);
        }
    }
    public event Action<bool>? LoopChanged;
    public bool Auditioning => range.HasValue;
    public event Action<int>? Moved;
    public event Action<string>? Failed;
    public event Action<bool>? PlayingChanged;
    public event Action<string, int>? StillRequested;

    public Playback(Grid host, int initialVolume)
    {
        Core.Initialize();
        vlc = new LibVLC("--no-video-title-show", "--no-sub-autodetect-file", "--no-snapshot-preview",
            "--no-metadata-network-access", "--no-osd", "--vout=direct3d11");
        viewport = host;
        try { active = CreateView(); }
        catch { vlc.Dispose(); throw; }
        volume = Math.Clamp(initialVolume, 0, 100);
        timer.Tick += Tick;
    }

    private VideoView CreateView()
    {
        var view = new VideoView { Focusable = false };
        try
        {
            view.MediaPlayer = new MediaPlayer(vlc)
            {
                EnableHardwareDecoding = true, EnableKeyInput = false, EnableMouseInput = false
            };
            viewport.Children.Add(view);
            view.UpdateLayout();
            return view;
        }
        catch { Release(view); throw; }
    }

    private void Release(VideoView view)
    {
        var native = view.MediaPlayer;
        view.MediaPlayer = null;
        native?.Dispose();
        viewport.Children.Remove(view);
        view.Dispose();
    }

    public void Show(string path, int ms, int duration, long videoShiftUs, int? hold = null, int audio = 0)
    {
        if (file == path && audioOrdinal == audio && Player.State is not VLCState.Ended and not VLCState.Error)
        {
            Seek(ms, hold);
            return;
        }
        if (!Workspace.IsLocal(path) || !File.Exists(path))
        {
            Error("媒体文件不可用，请核对原片位置或重新生成。");
            return;
        }
        timer.Stop();
        SetPlaying(false);
        if (lastSource != null && lastSource != path)
        {
            // Detach the input and its file handle, retaining only the output resources.
            // Each output needs its own HWND or an inactive picture can cover the live one.
            var next = idle ?? CreateView();
            if (file != null) Player.Media = null;
            active.Visibility = Visibility.Hidden;
            idle = active;
            active = next;
            active.Visibility = Visibility.Visible;
        }
        file = lastSource = path;
        audioOrdinal = audio;
        length = duration;
        shift = (int)Math.Round(videoShiftUs / 1000d);
        using var media = new Media(vlc, path, FromType.FromPath);
        // A zero-time pause may stop the demuxer before it has created a video
        // output. Prime it with a positive seek, then apply the exact pending time.
        media.AddOption(FormattableString.Invariant($":start-time={Math.Max(1, (hold ?? ms) - shift) / 1000d:F3}"));
        media.AddOption(FormattableString.Invariant($":audio-track={audioOrdinal}"));
        media.AddOption(":start-paused");
        media.AddOption(":no-spu");
        loading = true;
        selectingAudio = false;
        frameMs = 0;
        clock.Restart();
        Seek(ms, hold);
        if (!Player.Play(media)) Error("视频打开失败，请检查本地解码器和文件。");
        else timer.Start();
    }

    private void Error(string message)
    {
        Close();
        Failed?.Invoke(message);
    }

    public void Close()
    {
        timer.Stop();
        // set_media(NULL) stops and releases the input, but keeps the native
        // outputs with their HWNDs. Stop() tears them down on every project.
        if (file != null) Player.Media = null;
        file = null;
        loading = seekPending = false;
        range = null;
        heldPicture = null;
        Loop = false;
        SetPlaying(false);
    }

    public void Seek(int ms, int? hold = null)
    {
        if (file != null && !loading && Player.State == VLCState.Ended)
        {
            Show(file, ms, length, shift * 1000L, hold, audioOrdinal);
            return;
        }
        range = null;
        Loop = false;
        Position = Math.Clamp(ms, 0, hold.HasValue ? length : Math.Max(0, length - 1));
        heldPicture = hold;
        seekPending = !loading && file != null;
        if (Playing) CommitSeek();
        else if (file != null) StillRequested?.Invoke(file, Math.Max(0, FramePosition - shift));
        Moved?.Invoke(Position);
    }

    // Paused navigation shares the still request's debounce. Never decode a
    // succession of invisible native frames during keyboard repeats.
    public void CommitSeek()
    {
        if (!seekPending) return;
        seekPending = false;
        Player.Time = lastNative = Math.Max(0, FramePosition - shift);
        clock.Restart();
    }

    // Without a new range, resume the decoded frames and the existing audition.
    public void Play(int? from = null, (int End, Cue Last)? until = null, bool repeat = false)
    {
        if (file == null) return;
        if (Player.State == VLCState.Ended && !loading)
        {
            Show(file, from ?? Position, length, shift * 1000L, audio: audioOrdinal);
            if (file == null) return;
        }
        if (from is int start)
        {
            range = until is { } limit ? (start, limit.End, limit.Last) : null;
            Loop = repeat && range.HasValue;
        }
        if (heldPicture != null || from.HasValue && Position != from)
        {
            Position = from ?? Position;
            heldPicture = null;
            seekPending = !loading;
            Moved?.Invoke(Position);
        }
        if (!loading)
        {
            CommitSeek();
            Player.SetPause(false);
            clock.Restart();
        }
        timer.Start();
        SetPlaying(true);
    }

    public void Pause()
    {
        if (!loading && file != null && Player.State == VLCState.Playing)
        {
            Player.SetPause(true);
            long native = Player.Time;
            if (!seekPending && native >= 0 && native != lastNative)
                Position = (int)Math.Clamp(native + shift, 0, length);
        }
        SetPlaying(false);
        if (!loading) timer.Stop();
        Moved?.Invoke(Position);
    }

    public void SetVolume(int value)
    {
        volume = Math.Clamp(value, 0, 100);
        Player.Volume = volume;
    }

    public void SetRate(float speed)
    {
        rate = speed;
        if (file != null && !loading) Player.SetRate(rate);
    }

    private void SetPlaying(bool value)
    {
        if (Playing == value) return;
        Playing = value;
        PlayingChanged?.Invoke(value);
    }

    private void FinishRange()
    {
        if (range is not { } cue) return;
        if (Loop) { Play(cue.Start, (cue.End, cue.Last), repeat: true); return; }
        range = null;
        SetPlaying(false);
        timer.Stop();
        if (Player.State != VLCState.Ended) Player.SetPause(true);
        Position = Math.Min(length, cue.End);
        // The exclusive end belongs to the next cue. Hold an interior picture
        // while retaining the full audio range and exact resume point.
        heldPicture = Math.Max(cue.Last.Start, cue.Last.End - frameMs - 5);
        StillRequested?.Invoke(file!, Math.Max(0, FramePosition - shift));
        Moved?.Invoke(Position);
    }

    private void Tick(object? sender, EventArgs args)
    {
        var state = Player.State;
        if (state == VLCState.Error) { Error("当前文件无法预览。请检查片源和播放器。"); return; }
        if (loading)
        {
            if (clock.Elapsed.TotalSeconds > 12)
            {
                Error("视频打开超时，请检查文件是否能正常解码。");
                return;
            }
            if (state != VLCState.Paused || Player.VoutCount == 0) return;
            // MP4 can mark a non-default stream as disabled. VLC may ignore
            // :audio-track in that case. Force its native ES id before unpausing.
            var tracks = Player.AudioTrackDescription.Where(t => t.Id >= 0).ToArray();
            if (audioOrdinal >= tracks.Length) return;
            int id = tracks[audioOrdinal].Id;
            if (Player.AudioTrack != id)
            {
                if (!selectingAudio)
                {
                    selectingAudio = true;
                    if (!Player.SetAudioTrack(id)) Error("播放器无法选择与处理任务一致的音轨。");
                }
                return;
            }
            using var media = Player.Media;
            var video = media!.Tracks.FirstOrDefault(t => t.TrackType == TrackType.Video).Data.Video;
            frameMs = video.FrameRateNum > 0 && video.FrameRateDen > 0
                ? (int)Math.Clamp(Math.Ceiling(1000d * video.FrameRateDen / video.FrameRateNum), 1, 100) : 40;
            Player.Volume = volume;
            Player.SetRate(rate);
            loading = false;
            seekPending = true;
            CommitSeek();
            if (Playing) Player.SetPause(false);
            else timer.Stop();
            return;
        }
        if (state == VLCState.Ended)
        {
            if (Playing && range.HasValue) FinishRange();
            else { SetPlaying(false); Position = length; Moved?.Invoke(length); timer.Stop(); }
            return;
        }
        if (!Playing || state != VLCState.Playing) return;
        long native = Player.Time;
        if (native < 0) return;
        // libVLC publishes media clocks a few times per second. Interpolate only
        // between adjacent updates. A stalled decoder must not advance the cursor.
        if (lastNative != native)
        {
            if (Math.Abs(native - lastNative) > 1400 && clock.ElapsedMilliseconds < 220) return;
            lastNative = native;
            clock.Restart();
        }
        Position = (int)Math.Clamp(native + shift + Math.Min(320, clock.ElapsedMilliseconds * rate), 0, length);
        if (range is { } cue && Position >= cue.End) FinishRange();
        else Moved?.Invoke(Position);
    }

    public void Dispose()
    {
        Close();
        timer.Tick -= Tick;
        if (idle != null) Release(idle);
        Release(active);
        vlc.Dispose();
    }
}
