"use client";

// Per-number rotation settings (weight, daily cap, minimum gap) for the
// telephony configuration page (fork-owned, datasutram). Renders nothing when
// the server has rotation switched off or the configuration has no numbers.

import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
} from '@/components/ui/table';
import { detailFromError } from '@/lib/apiError';
import { useAuth } from '@/lib/auth';

import { type CallerIdNumber, getCallerIdStatus, listCallerIdNumbers, updateCallerIdNumber } from './api';

type Draft = { weight: string; daily_cap: string; min_gap_seconds: string };

function toDraft(n: CallerIdNumber): Draft {
    return {
        weight: String(n.rotation.weight),
        daily_cap: n.rotation.daily_cap == null ? '' : String(n.rotation.daily_cap),
        min_gap_seconds: String(n.rotation.min_gap_seconds),
    };
}

export default function CallerIdNumbersCard({
    configId,
    refreshKey,
}: {
    configId: number;
    /** Change it to reload, e.g. after numbers are added or removed. */
    refreshKey?: unknown;
}) {
    const { user, loading: authLoading, getAccessToken } = useAuth();
    const [available, setAvailable] = useState(false);
    const [numbers, setNumbers] = useState<CallerIdNumber[]>([]);
    const [drafts, setDrafts] = useState<Record<number, Draft>>({});
    const [savingId, setSavingId] = useState<number | null>(null);

    const load = useCallback(async () => {
        const token = await getAccessToken();
        const status = await getCallerIdStatus(token);
        if (status.error || !status.data?.enabled) return;
        setAvailable(true);
        const response = await listCallerIdNumbers(configId, token);
        if (response.error) {
            toast.error(detailFromError(response.error, 'Failed to load caller-ID rotation'));
            return;
        }
        const rows = response.data ?? [];
        setNumbers(rows);
        setDrafts(Object.fromEntries(rows.map((n) => [n.id, toDraft(n)])));
    }, [configId, getAccessToken]);

    useEffect(() => {
        if (authLoading || !user || !configId) return;
        load();
    }, [authLoading, user, configId, load, refreshKey]);

    const setField = (id: number, field: keyof Draft, value: string) =>
        setDrafts((d) => ({ ...d, [id]: { ...d[id], [field]: value } }));

    const save = async (n: CallerIdNumber) => {
        const draft = drafts[n.id];
        const weight = parseInt(draft.weight);
        const dailyCap = draft.daily_cap.trim() === '' ? null : parseInt(draft.daily_cap);
        const minGap = draft.min_gap_seconds.trim() === '' ? 0 : parseInt(draft.min_gap_seconds);
        if (!(weight >= 1 && weight <= 10)) return toast.error('Weight must be between 1 and 10');
        if (dailyCap !== null && !(dailyCap >= 1)) return toast.error('Daily cap must be 1 or more, or empty for no cap');
        if (!(minGap >= 0 && minGap <= 86400)) return toast.error('Minimum gap must be between 0 and 86400 seconds');

        setSavingId(n.id);
        try {
            const token = await getAccessToken();
            const response = await updateCallerIdNumber(
                configId,
                n.id,
                { weight, daily_cap: dailyCap, min_gap_seconds: minGap },
                token,
            );
            if (response.error) {
                toast.error(detailFromError(response.error, 'Failed to save rotation settings'));
                return;
            }
            if (response.data) {
                const saved = response.data;
                setNumbers((rows) => rows.map((r) => (r.id === saved.id ? saved : r)));
                setDrafts((d) => ({ ...d, [saved.id]: toDraft(saved) }));
                toast.success(`Saved rotation settings for ${saved.address}`);
            }
        } finally {
            setSavingId(null);
        }
    };

    if (!available || numbers.length === 0) return null;

    return (
        <Card>
            <CardHeader>
                <CardTitle>Caller-ID rotation</CardTitle>
                <CardDescription>
                    Used by campaigns with Caller-ID Rotation switched on. Weight applies to the
                    weighted strategy; daily cap resets at midnight; minimum gap is the shortest time
                    between two calls from the same number. Inactive numbers are never used.
                </CardDescription>
            </CardHeader>
            <CardContent>
                <Table>
                    <TableHeader>
                        <TableRow>
                            <TableHead>Number</TableHead>
                            <TableHead className="w-24">Weight</TableHead>
                            <TableHead className="w-32">Daily cap</TableHead>
                            <TableHead className="w-32">Min gap (s)</TableHead>
                            <TableHead className="w-28">Used today</TableHead>
                            <TableHead className="w-20" />
                        </TableRow>
                    </TableHeader>
                    <TableBody>
                        {numbers.map((n) => {
                            const draft = drafts[n.id] ?? toDraft(n);
                            const changed = JSON.stringify(draft) !== JSON.stringify(toDraft(n));
                            return (
                                <TableRow key={n.id} className={n.is_active ? undefined : 'opacity-60'}>
                                    <TableCell>
                                        <div className="font-mono text-sm">{n.address}</div>
                                        {n.label && <div className="text-xs text-muted-foreground">{n.label}</div>}
                                        {!n.is_active && <div className="text-xs text-muted-foreground">Inactive</div>}
                                    </TableCell>
                                    <TableCell>
                                        <Input
                                            type="number" min={1} max={10}
                                            aria-label={`Weight for ${n.address}`}
                                            value={draft.weight}
                                            onChange={(e) => setField(n.id, 'weight', e.target.value)}
                                        />
                                    </TableCell>
                                    <TableCell>
                                        <Input
                                            type="number" min={1} placeholder="No cap"
                                            aria-label={`Daily cap for ${n.address}`}
                                            value={draft.daily_cap}
                                            onChange={(e) => setField(n.id, 'daily_cap', e.target.value)}
                                        />
                                    </TableCell>
                                    <TableCell>
                                        <Input
                                            type="number" min={0} max={86400}
                                            aria-label={`Minimum gap for ${n.address}`}
                                            value={draft.min_gap_seconds}
                                            onChange={(e) => setField(n.id, 'min_gap_seconds', e.target.value)}
                                        />
                                    </TableCell>
                                    <TableCell className="text-sm">
                                        {n.used_today}
                                        {n.rotation.daily_cap != null && ` / ${n.rotation.daily_cap}`}
                                    </TableCell>
                                    <TableCell className="text-right">
                                        <Button
                                            size="sm"
                                            variant={changed ? 'default' : 'ghost'}
                                            disabled={!changed || savingId === n.id}
                                            onClick={() => save(n)}
                                        >
                                            {savingId === n.id ? 'Saving…' : 'Save'}
                                        </Button>
                                    </TableCell>
                                </TableRow>
                            );
                        })}
                    </TableBody>
                </Table>
            </CardContent>
        </Card>
    );
}
