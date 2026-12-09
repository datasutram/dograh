"use client";

// Caller-ID rotation card for the telephony configuration page (fork-owned,
// datasutram): rotation for API-triggered calls, per-number weight / daily
// cap / minimum gap, last-24h outcomes and low answer-rate pauses.
// Renders nothing when the server has rotation switched off.

import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Separator } from '@/components/ui/separator';
import { Switch } from '@/components/ui/switch';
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

import {
    type CallerIdNumber,
    type CallerIdStatsRow,
    DEFAULT_CAMPAIGN_ROTATION,
    getApiCallRotation,
    getCallerIdStats,
    getCallerIdStatus,
    listCallerIdNumbers,
    resumeCallerIdNumber,
    type RotationSettings,
    updateApiCallRotation,
    updateCallerIdNumber,
} from './api';
import RotationOptions from './RotationOptions';

type Draft = { weight: string; daily_cap: string; min_gap_seconds: string };

const STATS_WINDOW_HOURS = 24;

function toDraft(n: CallerIdNumber): Draft {
    return {
        weight: String(n.rotation.weight),
        daily_cap: n.rotation.daily_cap == null ? '' : String(n.rotation.daily_cap),
        min_gap_seconds: String(n.rotation.min_gap_seconds),
    };
}

function percent(value: number | null | undefined) {
    return value == null ? '—' : `${(value * 100).toFixed(1)}%`;
}

function seconds(value: number | null | undefined) {
    return value == null ? '—' : `${Math.round(value)}s`;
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
    const [stats, setStats] = useState<Record<number, CallerIdStatsRow>>({});
    const [drafts, setDrafts] = useState<Record<number, Draft>>({});
    const [savingId, setSavingId] = useState<number | null>(null);
    const [apiSettings, setApiSettings] = useState<RotationSettings>(DEFAULT_CAMPAIGN_ROTATION);
    const [apiDirty, setApiDirty] = useState(false);
    const [apiSaving, setApiSaving] = useState(false);

    const loadStats = useCallback(async (token: string) => {
        const response = await getCallerIdStats(configId, STATS_WINDOW_HOURS, token);
        if (response.data) {
            setStats(Object.fromEntries(response.data.numbers.map((s) => [s.id, s])));
        }
    }, [configId]);

    const load = useCallback(async () => {
        const token = await getAccessToken();
        const status = await getCallerIdStatus(token);
        if (status.error || !status.data?.enabled) return;
        setAvailable(true);
        const [list, api] = await Promise.all([
            listCallerIdNumbers(configId, token),
            getApiCallRotation(configId, token),
        ]);
        if (list.error) {
            toast.error(detailFromError(list.error, 'Failed to load caller-ID rotation'));
            return;
        }
        const rows = list.data ?? [];
        setNumbers(rows);
        setDrafts(Object.fromEntries(rows.map((n) => [n.id, toDraft(n)])));
        if (api.data) {
            setApiSettings(api.data.settings);
            setApiDirty(false);
        }
        await loadStats(token);
    }, [configId, getAccessToken, loadStats]);

    useEffect(() => {
        if (authLoading || !user || !configId) return;
        load();
    }, [authLoading, user, configId, load, refreshKey]);

    const setField = (id: number, field: keyof Draft, value: string) =>
        setDrafts((d) => ({ ...d, [id]: { ...d[id], [field]: value } }));

    const updateApi = (patch: Partial<RotationSettings>) => {
        setApiDirty(true);
        setApiSettings((s) => ({ ...s, ...patch }));
    };

    const saveApi = async () => {
        setApiSaving(true);
        try {
            const token = await getAccessToken();
            const response = await updateApiCallRotation(configId, apiSettings, token);
            if (response.error) {
                toast.error(detailFromError(response.error, 'Failed to save API-call rotation'));
                return;
            }
            if (response.data) setApiSettings(response.data.settings);
            setApiDirty(false);
            toast.success('Saved API-call rotation');
        } finally {
            setApiSaving(false);
        }
    };

    const saveNumber = async (n: CallerIdNumber) => {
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

    const resume = async (n: CallerIdNumber) => {
        const token = await getAccessToken();
        const response = await resumeCallerIdNumber(configId, n.id, token);
        if (response.error) {
            toast.error(detailFromError(response.error, 'Failed to resume number'));
            return;
        }
        toast.success(`${n.address} is back in rotation`);
        await loadStats(token);
    };

    if (!available || numbers.length === 0) return null;

    return (
        <Card>
            <CardHeader>
                <CardTitle>Caller-ID rotation</CardTitle>
                <CardDescription>
                    Campaigns switch rotation on in their own settings. Weight applies to the weighted
                    strategy; the daily cap resets at midnight; the minimum gap is the shortest time
                    between two calls from the same number. Inactive numbers are never used.
                </CardDescription>
            </CardHeader>
            <CardContent className="space-y-6">
                <div className="space-y-4">
                    <div className="flex items-center justify-between">
                        <div>
                            <Label htmlFor={`api-caller-id-${configId}`}>Rotate caller ID for API calls</Label>
                            <p className="text-sm text-muted-foreground">
                                Calls started through the agent API. Overrides the default caller ID;
                                a call that names a from number keeps it.
                            </p>
                        </div>
                        <Switch
                            id={`api-caller-id-${configId}`}
                            checked={apiSettings.enabled}
                            onCheckedChange={(enabled) => updateApi({ enabled })}
                        />
                    </div>
                    {apiSettings.enabled && (
                        <RotationOptions
                            idPrefix={`api-caller-id-${configId}`}
                            settings={apiSettings}
                            onChange={updateApi}
                            numbers={numbers}
                            telephonyConfigurationId={configId}
                            repeatLabel="Use a different number when calling the same customer again"
                        />
                    )}
                    {apiDirty && (
                        <div className="flex justify-end">
                            <Button size="sm" onClick={saveApi} disabled={apiSaving}>
                                {apiSaving ? 'Saving…' : 'Save API-call rotation'}
                            </Button>
                        </div>
                    )}
                </div>

                <Separator />

                <div className="overflow-x-auto">
                    <Table>
                        <TableHeader>
                            <TableRow>
                                <TableHead>Number</TableHead>
                                <TableHead className="w-20">Weight</TableHead>
                                <TableHead className="w-28">Daily cap</TableHead>
                                <TableHead className="w-28">Min gap (s)</TableHead>
                                <TableHead className="w-24">Today</TableHead>
                                <TableHead className="w-40">Last {STATS_WINDOW_HOURS}h</TableHead>
                                <TableHead className="w-40">Status</TableHead>
                                <TableHead className="w-20" />
                            </TableRow>
                        </TableHeader>
                        <TableBody>
                            {numbers.map((n) => {
                                const draft = drafts[n.id] ?? toDraft(n);
                                const changed = JSON.stringify(draft) !== JSON.stringify(toDraft(n));
                                const s = stats[n.id];
                                return (
                                    <TableRow key={n.id} className={n.is_active ? undefined : 'opacity-60'}>
                                        <TableCell>
                                            <div className="font-mono text-sm">{n.address}</div>
                                            {n.label && <div className="text-xs text-muted-foreground">{n.label}</div>}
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
                                        <TableCell className="text-sm">
                                            {s && s.attempts > 0 ? (
                                                <>
                                                    <div>{s.attempts} calls · {percent(s.answer_rate)} answered</div>
                                                    <div className="text-xs text-muted-foreground">
                                                        avg {seconds(s.avg_duration_seconds)} · {s.voicemail} voicemail · {s.no_answer} no answer
                                                    </div>
                                                </>
                                            ) : (
                                                <span className="text-muted-foreground">No calls</span>
                                            )}
                                        </TableCell>
                                        <TableCell className="text-sm">
                                            {!n.is_active ? (
                                                <span className="text-muted-foreground">Inactive</span>
                                            ) : s?.paused_until ? (
                                                <div className="space-y-1">
                                                    <div className="text-amber-600 dark:text-amber-400">
                                                        Paused until {new Date(s.paused_until).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                                                    </div>
                                                    {s.paused_answer_rate != null && (
                                                        <div className="text-xs text-muted-foreground">
                                                            answer rate {percent(s.paused_answer_rate)}
                                                        </div>
                                                    )}
                                                    <Button size="sm" variant="outline" onClick={() => resume(n)}>
                                                        Resume
                                                    </Button>
                                                </div>
                                            ) : (
                                                <span>Active</span>
                                            )}
                                        </TableCell>
                                        <TableCell className="text-right">
                                            <Button
                                                size="sm"
                                                variant={changed ? 'default' : 'ghost'}
                                                disabled={!changed || savingId === n.id}
                                                onClick={() => saveNumber(n)}
                                            >
                                                {savingId === n.id ? 'Saving…' : 'Save'}
                                            </Button>
                                        </TableCell>
                                    </TableRow>
                                );
                            })}
                        </TableBody>
                    </Table>
                </div>
            </CardContent>
        </Card>
    );
}
