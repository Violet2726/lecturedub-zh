using LibVLCSharp.Shared;
using LibVLCSharp.WPF;
using System.Diagnostics;
using System.IO;
using System.Windows.Threading;
using MediaPlayer = LibVLCSharp.Shared.MediaPlayer;

namespace LectureDub;

/// <summary>Only the dispatcher touches the player. Never re-enter VLC from native callbacks.</summary>
internal sealed class Playback : IDisposable
{
    private readonly VideoView surface;
    private readonly LibVLC vlc;
    private readonly MediaPlayer player;
    private readonly DispatcherTimer timer = new(DispatcherPriority.Background) { Interval = TimeSpan.FromMilliseconds(40) };
    private readonly Stopwatch clock = new();
    private string? file;
    private int shift, length, volume, frameMs;
    private (int Start, int End, Cue Last)? range;
    private int? heldPicture;
    private bool loading, seekPending;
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

    public Playback(VideoView view, int initialVolume)
    {
        Core.Initialize();
        vlc = new LibVLC("--no-video-title-show", "--no-sub-autodetect-file", "--no-snapshot-preview",
            "--no-metadata-network-access", "--no-osd", "--vout=direct3d11");
        player = new MediaPlayer(vlc) { EnableHardwareDecoding = true, EnableKeyInput = false, EnableMouseInput = false };
        surface = view;
        surface.MediaPlayer = player;
        volume = Math.Clamp(initialVolume, 0, 100);
        timer.Tick += Tick;
    }

    public void Show(string path, int ms, int duration, long videoShiftUs, int? hold = null)
    {
        if (file == path && player.State is not VLCState.Ended and not VLCState.Error)
        {
            Seek(ms, hold);
            return;
        }
        Close();
        if (!Workspace.IsLocal(path) || !File.Exists(path))
        {
            Failed?.Invoke("媒体文件不可用，请核对原片位置或重新生成。");
            return;
        }
        file = path;
        length = duration;
        shift = (int)Math.Round(videoShiftUs / 1000d);
        using var media = new Media(vlc, path, FromType.FromPath);
        // A zero-time pause may stop the demuxer before it has created a video
        // output. Prime it with a positive seek, then apply the exact pending time.
        media.AddOption(FormattableString.Invariant($":start-time={Math.Max(1, (hold ?? ms) - shift) / 1000d:F3}"));
        media.AddOption(":start-paused");
        media.AddOption(":no-spu");
        loading = true;
        frameMs = 0;
        clock.Restart();
        Seek(ms, hold);
        if (!player.Play(media)) Error("视频打开失败，请检查本地解码器和文件。");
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
        if (file != null) player.Stop();
        file = null;
        loading = seekPending = false;
        range = null;
        heldPicture = null;
        Loop = false;
        SetPlaying(false);
    }

    public void Seek(int ms, int? hold = null)
    {
        if (file != null && !loading && player.State == VLCState.Ended)
        {
            Show(file, ms, length, shift * 1000L, hold);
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
        player.Time = lastNative = Math.Max(0, FramePosition - shift);
        clock.Restart();
    }

    // Without a new range, resume the decoded frames and the existing audition.
    public void Play(int? from = null, (int End, Cue Last)? until = null, bool repeat = false)
    {
        if (file == null) return;
        if (player.State == VLCState.Ended && !loading)
        {
            Show(file, from ?? Position, length, shift * 1000L);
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
            player.SetPause(false);
            clock.Restart();
        }
        timer.Start();
        SetPlaying(true);
    }

    public void Pause()
    {
        if (!loading && file != null && player.State == VLCState.Playing)
        {
            player.SetPause(true);
            long native = player.Time;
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
        player.Volume = volume;
    }

    public void SetRate(float speed)
    {
        rate = speed;
        if (file != null && !loading) player.SetRate(rate);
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
        if (player.State != VLCState.Ended) player.SetPause(true);
        Position = Math.Min(length, cue.End);
        // The exclusive end belongs to the next cue. Hold an interior picture
        // while retaining the full audio range and exact resume point.
        heldPicture = Math.Max(cue.Last.Start, cue.Last.End - frameMs - 5);
        StillRequested?.Invoke(file!, Math.Max(0, FramePosition - shift));
        Moved?.Invoke(Position);
    }

    private void Tick(object? sender, EventArgs args)
    {
        var state = player.State;
        if (state == VLCState.Error) { Error("当前文件无法预览。请检查片源和播放器。"); return; }
        if (loading)
        {
            if (clock.Elapsed.TotalSeconds > 12)
            {
                Error("视频打开超时，请检查文件是否能正常解码。");
                return;
            }
            if (state != VLCState.Paused || player.VoutCount == 0) return;
            using var media = player.Media;
            var video = media!.Tracks.FirstOrDefault(t => t.TrackType == TrackType.Video).Data.Video;
            frameMs = video.FrameRateNum > 0 && video.FrameRateDen > 0
                ? (int)Math.Clamp(Math.Ceiling(1000d * video.FrameRateDen / video.FrameRateNum), 1, 100) : 40;
            player.Volume = volume;
            player.SetRate(rate);
            loading = false;
            seekPending = true;
            CommitSeek();
            if (Playing) player.SetPause(false);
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
        long native = player.Time;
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
        surface.MediaPlayer = null;
        player.Dispose();
        vlc.Dispose();
    }
}
