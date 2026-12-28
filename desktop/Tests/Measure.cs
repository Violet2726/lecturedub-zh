using System.Diagnostics;
using System.IO;
using System.Text.Json;
using LectureDub;

// Run the shipping process client with private local inputs. No media, reference audio,
// absolute machine path or benchmark-specific text is part of this test project.
internal sealed class Measure : IProgress<EngineEvent>
{
    private sealed record Scenario(string Input, string Output, Options Options, string? Stop,
        string? CancelStage, int CancelAfter, string? Delivery, string? ReplaceEnglish,
        int? EditLine, string? Text, int? ShiftEndMs, string? Spoken);

    private readonly Stopwatch elapsed = Stopwatch.StartNew();
    private readonly CancellationTokenSource cancel = new();
    private string? stage, cancelStage;
    private int cancelAfter;

    public void Report(EngineEvent ev)
    {
        if (ev.Event == "stage") stage = ev.Stage;
        if (ev.Event is "stage" or "completed" || ev.Current % 10 == 0)
            Console.WriteLine($"{elapsed.Elapsed.TotalSeconds:F2}   {ev.Event}  {ev.Label}  {ev.Current}/{ev.Total}   {ev.Summary}");
        if (cancelStage == stage && cancelStage != null &&
            (cancelAfter == 0 || ev.Event == "progress" && ev.Current >= cancelAfter))
            cancel.Cancel();
    }

    public static async Task<int> Execute(string install, string home, string path)
    {
        var request = JsonSerializer.Deserialize<Scenario>(File.ReadAllBytes(path), Format.Json)!;
        var workspace = new Workspace(Path.GetFullPath(home));
        var engine = new Engine(workspace, Path.GetFullPath(install));
        var health = await engine.Request<Health>(new { op = "health" });
        if (health.Missing.Length != 0) throw new InvalidDataException(string.Join(", ", health.Missing));
        if (!Workspace.IsLocal(request.Input) || !Workspace.IsLocal(request.Output)) throw new InvalidDataException("Local paths required");
        var metadata = await engine.Request<MediaInfo>(new { op = "probe",request.Input });
        Console.WriteLine($"Input {metadata.Duration} ms   {metadata.Width}×{metadata.Height} {metadata.Codec}");
        var project = new Project { Input=request.Input, Output=request.Output, Media=metadata,
            Options=request.Options, Stop=request.Stop };
        if (request.EditLine is int index)
        {
            var doc = await engine.Open(project);
            var track = request.ReplaceEnglish != null ? "en" : "zh";
            var cues = track == "en" ? doc.English : doc.Lines.Select(l => new Cue(l.Start,l.End,l.Chinese)).ToArray();
            var original = cues[index - 1];
            cues[index - 1] = original with { Text=request.ReplaceEnglish ?? request.Text ?? original.Text,
                End=original.End + (request.ShiftEndMs ?? 0) };
            var next = request.Spoken == null ? await engine.Save(project,doc.Revision,track,cues) :
                await engine.Request<Document>(new {op="spoken",project.Input,project.Output,doc.Revision,index,request.Spoken});
            if (next.Stage=="mux" || next.Revision==doc.Revision) throw new InvalidDataException("Edited revision not marked stale.");
            Console.WriteLine($"Edited {track} {index}, stale media blocked");
        }
        var probe = new Measure { cancelStage=request.CancelStage, cancelAfter=request.CancelAfter };
        try
        {
            var result = await engine.Run(project,probe,probe.cancel.Token);
            if (request.CancelStage != null) throw new InvalidDataException("Requested cancellation point was not reached.");
            var summary = new { result.Stage, result.Seconds, result.PeakMib,
                command_seconds=probe.elapsed.Elapsed.TotalSeconds,
                result.Stages, lines=result.Lines.Length, flags=result.Lines.Count(l=>l.Notes.Length>0) };
            Console.WriteLine(JsonSerializer.Serialize(summary,Format.Json));
            if (request.Delivery != null)
            {
                await engine.Request<JsonElement>(new {op="deliver", project.Input,project.Output,result.Revision,result.Edition, destination=request.Delivery, voice=true});
                Console.WriteLine("Verified delivery completed");
            }
        }
        catch (OperationCanceledException) when (probe.cancel.IsCancellationRequested)
        {
            using var latest = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(project.Output,"last-run.json")));
            if (latest.RootElement.GetProperty("status").GetString()!="interrupted") throw;
            Console.WriteLine("Interrupted with a recorded checkpoint");
        }
        finally { probe.cancel.Dispose(); }
        return 0;
    }
}
