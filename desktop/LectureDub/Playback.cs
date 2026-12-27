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
    private string? file, voice;
    private int start, shift, length, pendingSeek, volume;
    private int? stop;
    private bool loading, startPlaying;
    private long lastNative;
    private float rate = 1;
    public int Position { get; private set; }
    public bool Playing { get; private set; }
    public bool Loop { get; set; }
    public bool Auditioning => stop.HasValue;
    public event Action<int>? Moved;
    public event Action<string>? Failed;
    public event Action<bool>? PlayingChanged;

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

    public void Show(string path, int ms, int duration, long videoShiftUs = 0, string? audio = null, int audioStreams = 1)
    {
        if (file == path && voice == audio && player.State is not VLCState.Ended and not VLCState.Error)
        {
            Seek(ms);
            return;
        }
        Close();
        if (!Workspace.IsLocal(path) || !File.Exists(path) ||
            (audio != null && (!Workspace.IsLocal(audio) || !File.Exists(audio))))
        {
            Failed?.Invoke("媒体文件不可用，请核对原片位置或重新生成。");
            return;
        }
        file = path;
        voice = audio;
        length = duration;
        shift = (int)Math.Round(videoShiftUs / 1000d);
        using var media = new Media(vlc, path, FromType.FromPath);
        // A zero-time pause may stop the demuxer before it has created a video
        // output. Prime it with a positive seek, then apply the exact pending time.
        media.AddOption(FormattableString.Invariant($":start-time={Math.Max(1, ms - shift) / 1000d:F3}"));
        media.AddOption(":start-paused");
        media.AddOption(":no-spu");
        if (audio != null)
        {
            if (!media.AddSlave(MediaSlaveType.Audio, 4, new Uri(audio)))
            {
                Error("无法挂载中文人声，请检查配音预览。");
                return;
            }
            media.AddOption($":audio-track={audioStreams}");
        }
        loading = true;
        clock.Restart();
        Seek(ms);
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
        file = voice = null;
        loading = startPlaying = false;
        stop = null;
        SetPlaying(false);
    }

    public void Seek(int ms)
    {
        stop = null;
        startPlaying = false;
        pendingSeek = Position = Math.Clamp(ms, 0, Math.Max(0, length - 1));
        if (file != null && !loading)
        {
            player.Time = Math.Max(0, Position - shift);
            lastNative = Position - shift;
            clock.Restart();
        }
        Moved?.Invoke(Position);
    }

    public void Play(int from, int? until = null)
    {
        if (file == null) return;
        if (player.State == VLCState.Ended && !loading)
        {
            var path = file;
            var audio = voice;
            Show(path, from, length, shift * 1000L, audio);
        }
        start = from;
        Seek(from);
        stop = until;
        if (loading) startPlaying = true;
        else
        {
            player.SetPause(false);
            clock.Restart();
        }
        SetPlaying(true);
    }

    public void Pause()
    {
        startPlaying = false;
        if (!loading && file != null && player.State == VLCState.Playing) player.SetPause(true);
        SetPlaying(false);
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
            if (voice != null)
            {
                var tracks = player.AudioTrackDescription.Where(t => t.Id >= 0).ToArray();
                if (tracks.Length < 2) return;
                if (player.AudioTrack != tracks[^1].Id && !player.SetAudioTrack(tracks[^1].Id))
                {
                    Error("无法选择中文配音轨，请检查人声文件。");
                    return;
                }
            }
            loading = false;
            player.Volume = volume;
            player.SetRate(rate);
            player.Time = lastNative = Math.Max(0, pendingSeek - shift);
            if (startPlaying) player.SetPause(false);
            clock.Restart();
            return;
        }
        if (state == VLCState.Ended)
        {
            if (Playing && Loop && stop.HasValue) Play(start, stop.Value);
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
        if (stop is int end && Position >= end)
        {
            if (Loop) { Play(start, end); return; }
            Pause();
            Position = end;
        }
        Moved?.Invoke(Position);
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
