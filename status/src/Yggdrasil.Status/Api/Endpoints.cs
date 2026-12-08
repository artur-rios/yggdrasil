using Yggdrasil.Status.Model;

namespace Yggdrasil.Status.Api;

public static class Endpoints
{
    public const string CorsPolicy = "console";

    // How long a client should wait before asking again when the first refresh has not finished.
    // A refresh takes at most the 5 s probe timeout plus Docker's answer.
    private const string RetryAfterSeconds = "5";

    public static void MapStatusApi(this WebApplication app)
    {
        // Answered from memory on both ports, so it says "the process serves HTTP" and nothing about
        // Docker or the applications: a dead Docker proxy must not get this container restarted.
        app.MapGet("/healthz", () => Results.Text("ok"));

        var api = app.MapGroup("/api")
            .AddEndpointFilter<BearerTokenFilter>()
            .RequireCors(CorsPolicy);

        api.MapGet("/status", (StatusSnapshotStore store) =>
            store.Current is { } snapshot ? Results.Ok(snapshot) : NotReady());

        api.MapGet("/systems/{id}", (string id, StatusSnapshotStore store) =>
        {
            if (store.Current is not { } snapshot)
            {
                return NotReady();
            }

            var system = snapshot.Systems.FirstOrDefault(s => string.Equals(s.Id, id, StringComparison.Ordinal));
            return system is null ? Results.NotFound() : Results.Ok(system);
        });

        // The one endpoint that waits on probes, and only for a console that asked: at most the 5 s
        // timeout of a report.
        api.MapPost("/status/refresh", async (StatusSnapshotStore store, DetailedHealthRefresher refresher) =>
        {
            if (store.Current is null)
            {
                return NotReady();
            }

            await refresher.RefreshAsync();
            return Results.Ok(store.Current);
        });

        var internalApi = app.MapGroup("/internal")
            .AddEndpointFilter<InternalPortFilter>();

        // The targets come from the catalog alone, so they are ready before the first refresh and
        // do not change while the process lives.
        internalApi.MapGet("/prometheus/targets", (HostCatalog catalog) => Results.Ok(PrometheusTargets.From(catalog)));

        // Never 503: "not ready" is itself a metric, so an alert can tell a starting API from a dead one.
        internalApi.MapGet("/metrics", (StatusSnapshotStore store) =>
            Results.Text(HealthMetrics.Render(store.Current), HealthMetrics.ContentType));
    }

    // 503 with Retry-After rather than a snapshot of "unknown": the process has not looked yet, and
    // an all-unknown answer would be indistinguishable from "Docker is unreachable", which is a real
    // fault worth showing. This lasts for the first refresh only, a few seconds after start.
    private static IResult NotReady() => new RetryAfterResult();

    private sealed class RetryAfterResult : IResult
    {
        public Task ExecuteAsync(HttpContext httpContext)
        {
            httpContext.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
            httpContext.Response.Headers.RetryAfter = RetryAfterSeconds;
            return Task.CompletedTask;
        }
    }
}

public static class PrometheusTargets
{
    public const string EnvironmentLabel = "environment";

    // This host's environments only: an application that is not deployed to one of them has nothing to
    // scrape, and would sit in Prometheus as a target that is always down. An application once per
    // environment, at its environment's network alias and labelled with it; a platform component once.
    public static IReadOnlyList<ScrapeTargetGroup> From(HostCatalog catalog) =>
        catalog.Systems
            .SelectMany(system => system.Applications
                .Where(application => application.Metrics is not null)
                .SelectMany(catalog.TargetsOf)
                .Select(target =>
                {
                    var application = target.Application;
                    var labels = new Dictionary<string, string>
                    {
                        ["system"] = system.Id,
                        ["app"] = application.Id,
                        ["kind"] = KindName(application.Kind),
                    };

                    if (target.Environment is not null)
                    {
                        labels[EnvironmentLabel] = target.Environment;
                    }

                    // Prometheus reads labels starting with "__" as scrape settings; this one replaces
                    // the job's default /metrics for this target only.
                    if (application.MetricsPath is not null)
                    {
                        labels["__metrics_path__"] = application.MetricsPath;
                    }

                    return new ScrapeTargetGroup([target.Metrics!], labels);
                }))
            .ToList();

    private static string KindName(ApplicationKind kind) => kind.ToString().ToLowerInvariant();
}
