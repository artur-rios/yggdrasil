using System.Globalization;
using System.Text;
using Yggdrasil.Status.Model;

namespace Yggdrasil.Status.Api;

/// <summary>
/// The latest snapshot as Prometheus text exposition, for GET /internal/metrics: what the alert rules
/// read to say that an application is down, which no scrape of the application itself can say once it
/// is not there to be scraped.
/// </summary>
public static class HealthMetrics
{
    public const string ContentType = "text/plain; version=0.0.4; charset=utf-8";

    private const string Ready = "yggdrasil_status_ready";
    private const string LastRefresh = "yggdrasil_status_last_refresh_timestamp_seconds";
    private const string ApplicationStatus = "yggdrasil_application_status";

    private static readonly StatusLevel[] Levels = Enum.GetValues<StatusLevel>();

    public static string Render(HostStatus? snapshot)
    {
        var output = new StringBuilder();
        Header(output, Ready, "1 once the first refresh has completed, 0 before.");
        output.Append(Ready).Append(' ').Append(snapshot is null ? '0' : '1').Append('\n');
        if (snapshot is null)
        {
            return output.ToString();
        }

        Header(output, LastRefresh, "When the last completed refresh was generated, in Unix seconds.");
        output.Append(LastRefresh).Append(' ')
            .Append(snapshot.GeneratedAt.ToUnixTimeSeconds().ToString(CultureInfo.InvariantCulture)).Append('\n');

        Header(output, ApplicationStatus, "1 for the current status of an application in an environment, 0 for each other status.");
        var onDemand = snapshot.Environments.ToDictionary(environment => environment.Id, environment => environment.OnDemand);
        foreach (var system in snapshot.Systems)
        {
            foreach (var environment in system.Environments)
            {
                foreach (var application in environment.Applications)
                {
                    if (application.Kind == ApplicationKind.Platform)
                    {
                        continue;
                    }

                    Series(output, system.Id, application, environment.Environment, onDemand.GetValueOrDefault(environment.Environment));
                }
            }

            // A platform component serves the whole host, so once, with its status where it is not
            // stopped on purpose: in the first environment that is not on demand, else the first.
            var platform = system.Environments
                .SelectMany(environment => environment.Applications
                    .Where(application => application.Kind == ApplicationKind.Platform)
                    .Select(application => (environment, application)))
                .GroupBy(entry => entry.application.Id, StringComparer.Ordinal);
            foreach (var component in platform)
            {
                var chosen = component.FirstOrDefault(entry => !onDemand.GetValueOrDefault(entry.environment.Environment));
                var (_, application) = chosen.application is null ? component.First() : chosen;
                Series(output, system.Id, application, null, false);
            }
        }

        return output.ToString();
    }

    private static void Header(StringBuilder output, string name, string help) =>
        output.Append("# HELP ").Append(name).Append(' ').Append(help).Append('\n')
            .Append("# TYPE ").Append(name).Append(" gauge\n");

    private static void Series(StringBuilder output, string system, ApplicationStatus application, string? environment, bool onDemand)
    {
        foreach (var level in Levels)
        {
            output.Append(ApplicationStatus).Append("{system=\"").Append(Escape(system))
                .Append("\",app=\"").Append(Escape(application.Id))
                .Append("\",kind=\"").Append(application.Kind.ToString().ToLowerInvariant()).Append('"');
            if (environment is not null)
            {
                output.Append(",environment=\"").Append(Escape(environment))
                    .Append("\",on_demand=\"").Append(onDemand ? "true" : "false").Append('"');
            }

            output.Append(",status=\"").Append(Name(level)).Append("\"} ")
                .Append(application.Status == level ? '1' : '0').Append('\n');
        }
    }

    private static string Name(StatusLevel level) => level switch
    {
        StatusLevel.Up => "up",
        StatusLevel.Degraded => "degraded",
        StatusLevel.Down => "down",
        StatusLevel.NotDeployed => "not_deployed",
        StatusLevel.Unknown => "unknown",
        StatusLevel.Stopped => "stopped",
        _ => throw new ArgumentOutOfRangeException(nameof(level), level, null),
    };

    // The exposition format's label value escapes: backslash, double quote and line feed.
    private static string Escape(string value) =>
        value.Replace("\\", "\\\\", StringComparison.Ordinal)
            .Replace("\"", "\\\"", StringComparison.Ordinal)
            .Replace("\n", "\\n", StringComparison.Ordinal);
}
