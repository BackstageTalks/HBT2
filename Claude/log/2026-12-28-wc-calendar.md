# Daily World Championship season rollover

The existing indexed route and file order apply by default. With `HBT_WC_CALENDAR=on`, the daily men's championship page can also use its own calendar year ahead of the club index. For a provider ID in multiple seasons, the loader checks the ordered team IDs and the UTC start. It uses one verified regulation result, or the cancellation when uncontested. Conflicting or incomplete evidence is withheld and counted. Raw season files and the annual index stay intact.

Offline checks on Windows reproduced the stale pending fixture on the previous head. All 55 feed, calendar, nations, settlement and daily tests now pass, with both transition directions, six simultaneous conflicts withheld and exactly two mocked requests per refresh. Synthetic evaluation and dry run pass. The full suite passed 222 of 244, with the same 22 unrelated failures as the previous head (215 of 237). These involve Windows paths, Git subprocesses, symlink permissions and checkout line endings. No workflow ran.

The real provider season label remains unverified. A disputed event may need investigation before settlement. Leave the switch unset or revert the change to restore indexed reads. No schedule, runtime configuration, request budget or model change.
