using Yggdrasil.Status.Api;
using Yggdrasil.Status.Docker;
using Yggdrasil.Status.Model;

namespace Yggdrasil.Status.Tests;

public class HealthMetricsTests
{
    private static readonly string[] Statuses = ["up", "degraded", "down", "not_deployed", "unknown", "stopped"];

    private readonly HostCatalog catalog = TestData.OnHost();

    private static ContainerDetails Container(string state = "running") =>
        new("c", state, null, state == "running" ? TestData.Now.AddDays(-1) : null, false, "i", new Dictionary<string, string>());

    private static readonly Observation Up = new(new DockerObservation.Found(Container()), TestData.Probe());
    private static readonly Observation Exited = new(new DockerObservation.Found(Container("exited")), null);

    private HostStatus Snapshot(Action<Dictionary<string, Observation>>? change = null, DateTimeOffset? at = null)
    {
        var observations = catalog.Targets.ToDictionary(t => t.Key, _ => Up);
        change?.Invoke(observations);
        return new SnapshotBuilder(catalog, TestData.Options()).Build(observations, at ?? TestData.Now);
    }

    private static string Series(string system, string app, string kind, string? environment, bool? onDemand, string status, int value)
    {
        var environmentLabels = environment is null ? "" : $",environment=\"{environment}\",on_demand=\"{(onDemand == true ? "true" : "false")}\"";
        return $"yggdrasil_application_status{{system=\"{system}\",app=\"{app}\",kind=\"{kind}\"{environmentLabels},status=\"{status}\"}} {value}";
    }

    private static string[] Lines(string output) => output.Split('\n', StringSplitOptions.RemoveEmptyEntries);

    [Fact]
    public void GivenNoSnapshot_WhenRendered_ThenOnlyNotReady()
    {
        var lines = Lines(HealthMetrics.Render(null));

        Assert.Contains("yggdrasil_status_ready 0", lines);
        Assert.Contains("# TYPE yggdrasil_status_ready gauge", lines);
        Assert.Contains(lines, line => line.StartsWith("# HELP yggdrasil_status_ready ", StringComparison.Ordinal));
        Assert.DoesNotContain(lines, line => line.Contains("yggdrasil_application_status", StringComparison.Ordinal));
        Assert.DoesNotContain(lines, line => line.Contains("last_refresh", StringComparison.Ordinal));
    }

    [Fact]
    public void GivenASnapshot_WhenRendered_ThenReadyAndTheRefreshTimeAreGiven()
    {
        var snapshot = Snapshot(at: new DateTimeOffset(2025, 12, 8, 13, 20, 0, TimeSpan.Zero));

        var lines = Lines(HealthMetrics.Render(snapshot));

        Assert.Contains("yggdrasil_status_ready 1", lines);
        Assert.Contains("yggdrasil_status_last_refresh_timestamp_seconds 1765200000", lines);
        Assert.Contains("# TYPE yggdrasil_status_last_refresh_timestamp_seconds gauge", lines);
    }

    [Fact]
    public void GivenAnApplicationDown_WhenRendered_ThenItsDownSeriesIsOneAndTheOthersZero()
    {
        var snapshot = Snapshot(o => o["heimdall-api.production"] = Exited);

        var lines = Lines(HealthMetrics.Render(snapshot));

        foreach (var status in Statuses)
        {
            Assert.Contains(Series("heimdall", "heimdall-api", "api", "production", false, status, status == "down" ? 1 : 0), lines);
        }
    }

    [Fact]
    public void GivenAnOnDemandEnvironment_WhenRendered_ThenItsSeriesSayOnDemandTrue()
    {
        var snapshot = Snapshot();

        var lines = Lines(HealthMetrics.Render(snapshot));

        Assert.Contains(Series("heimdall", "heimdall-api", "api", "development", true, "up", 1), lines);
        Assert.Contains(Series("heimdall", "heimdall-api", "api", "production", false, "up", 1), lines);
    }

    [Fact]
    public void GivenAPlatformComponentInThreeEnvironments_WhenRendered_ThenOneSetWithoutEnvironment()
    {
        var snapshot = Snapshot();

        var lines = Lines(HealthMetrics.Render(snapshot));

        var traefik = lines.Where(line => line.Contains("app=\"traefik\"", StringComparison.Ordinal)).ToArray();
        Assert.Equal(Statuses.Length, traefik.Length);
        Assert.Contains(Series("yggdrasil", "traefik", "platform", null, null, "up", 1), traefik);
        Assert.DoesNotContain(traefik, line => line.Contains("environment=", StringComparison.Ordinal));
        Assert.DoesNotContain(traefik, line => line.Contains("on_demand=", StringComparison.Ordinal));
    }

    [Fact]
    public void GivenAPlatformComponentStoppedInAnOnDemandEnvironment_WhenRendered_ThenItsStatusIsTheNonOnDemandOnes()
    {
        // The platform component says stopped in on-demand development and up in production.
        var snapshot = Snapshot();
        var platform = snapshot.Systems.Single(s => s.Id == "yggdrasil");
        var environments = platform.Environments
            .Select(environment => snapshot.Environments.Single(e => e.Id == environment.Environment).OnDemand
                ? environment with
                {
                    Applications = environment.Applications.Select(a => a with { Status = StatusLevel.Stopped }).ToList(),
                }
                : environment)
            .ToList();
        Assert.Contains(environments, e => e.Applications.All(a => a.Status == StatusLevel.Stopped));
        snapshot = snapshot with
        {
            Systems = snapshot.Systems.Select(s => s.Id == "yggdrasil" ? s with { Environments = environments } : s).ToList(),
        };

        var lines = Lines(HealthMetrics.Render(snapshot));

        Assert.Contains(Series("yggdrasil", "traefik", "platform", null, null, "up", 1), lines);
        Assert.Contains(Series("yggdrasil", "traefik", "platform", null, null, "stopped", 0), lines);
    }

    [Fact]
    public void GivenALabelValueWithAQuoteOrBackslash_WhenRendered_ThenItIsEscaped()
    {
        var snapshot = Snapshot();
        var system = snapshot.Systems[0];
        var environment = system.Environments[0];
        var application = environment.Applications[0] with { Id = "we\"ird\\app\nx" };
        var odd = snapshot with
        {
            Systems = [system with { Environments = [environment with { Applications = [application] }] }],
        };

        var output = HealthMetrics.Render(odd);

        Assert.Contains("app=\"we\\\"ird\\\\app\\nx\"", output);
    }
}
