import { Link } from 'react-router-dom';
import { Card, DataTable } from '../../components/ui';
import type { Call } from './types';

export function ViewerRecentCallsCard({ calls }: { calls: Call[] }) {
    return (
        <Card
            title="Recent calls"
            actions={
                <Link className="text-sm text-brand-text underline" to="/history">
                    Call history
                </Link>
            }
        >
            <DataTable
                rows={calls}
                rowKey={r => r.call_id}
                caption="Five most recent calls"
                empty="No recorded calls."
                columns={[
                    {
                        key: 'start',
                        header: 'Started',
                        render: r =>
                            r.start_time ? (
                                <time dateTime={r.start_time}>
                                    {new Date(r.start_time).toLocaleString()}
                                </time>
                            ) : (
                                'Unknown'
                            ),
                    },
                    { key: 'agent', header: 'Agent', render: r => r.context_name || 'Unknown' },
                    { key: 'caller', header: 'Caller', render: r => r.caller_number || 'Unknown' },
                    { key: 'outcome', header: 'Outcome', render: r => r.outcome || 'Unknown' },
                ]}
            />
        </Card>
    );
}
