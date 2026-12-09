# Third-party notices

Some dashboards in this directory are vendored from other projects, under the MIT licence. They are copied at the
commit named below and changed only as listed, so a later upstream version can be applied again. Dashboards not
named here are original to yggdrasil. This file is not a dashboard: the renderer copies `*.json` only, so it is
not provisioned to Grafana.

## ASP.NET Core dashboards (microsoft/aspire-samples)

Source commit: `02cbd9dacd372bf9a483b8a9bbc7bba01371948d` of https://github.com/microsoft/aspire-samples.

- `aspnetcore.json` (schemaVersion 39): https://github.com/microsoft/aspire-samples/blob/02cbd9dacd372bf9a483b8a9bbc7bba01371948d/samples/Metrics/grafana/dashboards/aspnetcore.json
- `aspnetcore-endpoint.json` (schemaVersion 39): https://github.com/microsoft/aspire-samples/blob/02cbd9dacd372bf9a483b8a9bbc7bba01371948d/samples/Metrics/grafana/dashboards/aspnetcore-endpoint.json

Licence: https://github.com/microsoft/aspire-samples/blob/02cbd9dacd372bf9a483b8a9bbc7bba01371948d/LICENSE

Changes from upstream, in both files:

- Removed `__inputs`, `__requires`, `__elements` (empty) and, in `aspnetcore.json`, `gnetId`.
- Every data source reference (panels, targets, variables) is `{"type": "prometheus", "uid": "prometheus-${server}"}`
  instead of the import-time `PBFA97CFB590B2093`.
- Added the `server` custom variable (single-select, filled by the renderer) as the first variable.
- The `job` and `instance` variables became `environment` (`label_values(http_server_active_requests,environment)`)
  and `app` (`label_values(http_server_active_requests{environment=~"$environment"},app)`), and every query's
  `job=~"$job", instance=~"$instance"` matchers became `environment=~"$environment", app=~"$app"`: yggdrasil scrapes
  every API under the one job `catalog` and labels each target with `environment` and `app`.
- New `uid` (`yggdrasil-aspnetcore`, `yggdrasil-aspnetcore-endpoint`); `editable` is false; `schemaVersion` is kept
  as upstream so Grafana migrates it on load; `refresh` is `1m` (was `10s`); `yggdrasil` added to `tags`; `description` names the
  source and licence; `links` replaced by the yggdrasil links bar (Overview, Servers, and in the endpoint dashboard
  the ASP.NET Core dashboard, keeping `server`, `environment` and `app`).
- `aspnetcore.json`: the two links to the endpoint dashboard (Top 10 tables) open `yggdrasil-aspnetcore-endpoint` and
  keep `${server:queryparam}`, `${environment:queryparam}` and `${app:queryparam}` in place of the job and instance
  variables.
- `aspnetcore-endpoint.json`: dropped the `Route` column link of the Unhandled Exceptions table, which pointed at this
  dashboard itself (by its old uid) and whose query has no `Route` field.

Licence text, as published at that commit:

    MIT License

    Copyright (c) .NET Foundation. All rights reserved.

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE

## Traefik dashboard (traefik/traefik)

Source commit: `43b27758c5ffc5fd92f50652fa1bcb7a4d97cf2b` of https://github.com/traefik/traefik.

- `traefik.json` (schemaVersion 37): https://github.com/traefik/traefik/blob/43b27758c5ffc5fd92f50652fa1bcb7a4d97cf2b/contrib/grafana/traefik.json

Licence: https://github.com/traefik/traefik/blob/43b27758c5ffc5fd92f50652fa1bcb7a4d97cf2b/LICENSE.md

Changes from upstream:

- Removed `__inputs`, `__requires`, `__elements` and `gnetId`, and the `DS_PROMETHEUS` data source variable.
- Every data source reference is `{"type": "prometheus", "uid": "prometheus-${server}"}` instead of
  `${DS_PROMETHEUS}`.
- Added the `server` custom variable (single-select, filled by the renderer) as the first variable.
- New `uid` (`yggdrasil-traefik`); `editable` is false (as upstream); `schemaVersion` is kept as upstream so
  Grafana migrates it on load; `refresh` is `1m` (was off); `yggdrasil` added to
  `tags`; `description` names the source and licence; `links` is the yggdrasil links bar (Overview, Servers).
- Queries and panels are as upstream (they have no `job` or `instance` matcher).

Licence text, as published at that commit:

    The MIT License (MIT)

    Copyright (c) 2016-2020 Containous SAS; 2020-2025 Traefik Labs

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in
    all copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
    THE SOFTWARE.
