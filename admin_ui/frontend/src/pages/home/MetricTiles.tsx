import { StatTile } from '../../components/ui';
import type { Stats, Latency, Activity } from './types';

export function MetricTiles({
    stats,
    latency,
    activity,
    statsFailed = false,
    latencyFailed = false,
    activityFailed = false,
}: {
    stats?: Stats;
    latency?: Latency;
    activity?: Activity;
    statsFailed?: boolean;
    latencyFailed?: boolean;
    activityFailed?: boolean;
}) {
    const missing = (failed: boolean) => failed ? 'Unavailable' : 'Loading…';
    const received = (hint: string, failed: boolean) => failed
        ? `Last received · refresh failed · ${hint}` : hint;
    const total = stats?.total;
    const hint = stats
        ? `Last ${stats.window_hours} hours · ${total} calls`
        : statsFailed ? 'Call history unavailable' : 'Loading call history';
    const trend = activityFailed ? undefined : activity?.buckets;
    const samples = latency?.stacks
        .filter(s => s.samples > 0 && Number.isFinite(s.median_ms))
        .sort((a, b) => b.samples - a.samples || a.stack.localeCompare(b.stack));
    const dominant = samples?.[0];
    return (
        <section aria-label="Call metrics" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatTile
                label="Recorded calls"
                value={total === undefined ? missing(statsFailed) : total || 'No samples yet'}
                hint={received(hint, !!stats && statsFailed)}
                trend={total ? trend?.map(b => b.calls) : undefined}
            />
            <StatTile
                label="Successful calls"
                value={
                    stats
                        ? stats.total
                            ? Math.round(
                                  ((stats.completed + stats.transferred) * 100) / stats.total
                              ) + '%'
                            : 'No samples yet'
                        : missing(statsFailed)
                }
                hint={received(hint, !!stats && statsFailed)}
                trend={
                    total
                        ? trend?.filter(b => b.calls).map(b => (100 * b.successful) / b.calls)
                        : undefined
                }
            />
            <StatTile
                label="Median turn latency"
                value={
                    dominant
                        ? (dominant.median_ms / 1000).toFixed(2) + ' s'
                        : latency
                          ? 'No samples yet'
                          : missing(latencyFailed)
                }
                hint={received(
                    dominant
                        ? `${dominant.stack} · ${dominant.samples} turns · last ${latency!.window_hours} hours`
                        : latency
                          ? `Last ${latency.window_hours} hours · 0 observed turns`
                          : latencyFailed ? 'Turn observations unavailable' : 'Loading turn observations',
                    !!latency && latencyFailed)
                }
            />
            <StatTile
                label="Active calls"
                value={activity ? activity.active_calls ?? 'Unavailable' : missing(activityFailed)}
                hint={received(
                    !activity && !activityFailed ? 'Loading session sample'
                        : activity?.active_calls == null ? 'No fresh session sample'
                        : 'Latest session sample',
                    !!activity && activityFailed)
                }
            />
        </section>
    );
}
