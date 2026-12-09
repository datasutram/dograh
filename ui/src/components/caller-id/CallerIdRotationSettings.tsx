"use client";

// Caller-ID rotation toggle for the campaign create / edit pages
// (fork-owned, datasutram). Renders nothing when the server has rotation
// switched off, so an upstream-only deployment looks unchanged.

import Link from 'next/link';
import { type Ref, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';

import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { Switch } from '@/components/ui/switch';
import { detailFromError } from '@/lib/apiError';
import { useAuth } from '@/lib/auth';

import {
    type CallerIdNumber,
    type CampaignRotationSettings,
    DEFAULT_CAMPAIGN_ROTATION,
    getCallerIdStatus,
    getCampaignRotation,
    listCallerIdNumbers,
    type RotationStrategy,
    updateCampaignRotation,
} from './api';

export interface CallerIdRotationHandle {
    /** Persist the settings for a campaign; returns an error message or null. */
    save: (campaignId: number) => Promise<string | null>;
}

interface CallerIdRotationSettingsProps {
    ref?: Ref<CallerIdRotationHandle>;
    /** Set on the edit page; the create page saves after the campaign exists. */
    campaignId?: number;
    telephonyConfigurationId?: number | null;
}

export default function CallerIdRotationSettings({
    ref,
    campaignId,
    telephonyConfigurationId,
}: CallerIdRotationSettingsProps) {
    const { user, loading: authLoading, getAccessToken } = useAuth();
    const [available, setAvailable] = useState(false);
    const [settings, setSettings] = useState<CampaignRotationSettings>(DEFAULT_CAMPAIGN_ROTATION);
    const [numbers, setNumbers] = useState<CallerIdNumber[]>([]);
    const [loadError, setLoadError] = useState<string | null>(null);
    const dirty = useRef(false);
    const loadedConfigId = useRef<number | null | undefined>(undefined);

    useEffect(() => {
        if (authLoading || !user) return;
        let cancelled = false;
        (async () => {
            const token = await getAccessToken();
            const status = await getCallerIdStatus(token);
            if (cancelled || status.error || !status.data?.enabled) return;
            setAvailable(true);
            if (campaignId) {
                const current = await getCampaignRotation(campaignId, token);
                if (cancelled) return;
                if (current.error) {
                    setLoadError(detailFromError(current.error, 'Failed to load caller-ID rotation'));
                } else if (current.data && !dirty.current) {
                    setSettings(current.data.settings);
                }
            }
        })();
        return () => { cancelled = true; };
    }, [authLoading, user, getAccessToken, campaignId]);

    useEffect(() => {
        if (!available || !telephonyConfigurationId) {
            setNumbers([]);
            return;
        }
        // Numbers belong to one configuration: a different configuration
        // invalidates any subset picked for the previous one.
        if (loadedConfigId.current !== undefined && loadedConfigId.current !== telephonyConfigurationId) {
            setSettings((s) => ({ ...s, number_ids: null }));
        }
        loadedConfigId.current = telephonyConfigurationId;
        let cancelled = false;
        (async () => {
            const token = await getAccessToken();
            const response = await listCallerIdNumbers(telephonyConfigurationId, token);
            if (!cancelled && response.data) setNumbers(response.data);
        })();
        return () => { cancelled = true; };
    }, [available, telephonyConfigurationId, getAccessToken]);

    const update = useCallback((patch: Partial<CampaignRotationSettings>) => {
        dirty.current = true;
        setSettings((s) => ({ ...s, ...patch }));
    }, []);

    useImperativeHandle(ref, () => ({
        save: async (targetCampaignId: number) => {
            if (!available) return null;
            // A new campaign with rotation left off needs nothing stored.
            if (!dirty.current && (!campaignId || !settings.enabled)) return null;
            const token = await getAccessToken();
            const response = await updateCampaignRotation(targetCampaignId, settings, token);
            if (response.error) {
                return detailFromError(response.error, 'Failed to save caller-ID rotation');
            }
            dirty.current = false;
            return null;
        },
    }), [available, campaignId, settings, getAccessToken]);

    if (!available) return null;

    const activeNumbers = numbers.filter((n) => n.is_active);
    const chosen = new Set(settings.number_ids ?? []);
    const poolSize = settings.number_ids
        ? activeNumbers.filter((n) => chosen.has(n.id)).length
        : activeNumbers.length;

    const toggleNumber = (id: number, checked: boolean) => {
        const next = new Set(chosen);
        if (checked) next.add(id); else next.delete(id);
        update({ number_ids: next.size ? Array.from(next).sort((a, b) => a - b) : null });
    };

    return (
        <div className="space-y-6">
            <Separator />
            <div className="space-y-4">
                <div className="flex items-center justify-between">
                    <div>
                        <Label htmlFor="caller-id-rotation">Caller-ID Rotation</Label>
                        <p className="text-sm text-muted-foreground">
                            {settings.enabled
                                ? `Rotating across ${poolSize} active number${poolSize === 1 ? '' : 's'}`
                                : 'Spread calls across your caller IDs with weights, daily caps and retry rules'}
                        </p>
                    </div>
                    <Switch
                        id="caller-id-rotation"
                        checked={settings.enabled}
                        onCheckedChange={(enabled) => update({ enabled })}
                    />
                </div>

                {loadError && <p className="text-sm text-destructive">{loadError}</p>}

                {settings.enabled && (
                    <div className="space-y-4 pl-4 border-l-2 border-muted">
                        <div className="space-y-2">
                            <Label htmlFor="caller-id-strategy">Strategy</Label>
                            <Select
                                value={settings.strategy}
                                onValueChange={(strategy) => update({ strategy: strategy as RotationStrategy })}
                            >
                                <SelectTrigger id="caller-id-strategy">
                                    <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                    <SelectItem value="round_robin">Round robin (equal share)</SelectItem>
                                    <SelectItem value="weighted_round_robin">Weighted (use number weights)</SelectItem>
                                </SelectContent>
                            </Select>
                            <p className="text-sm text-muted-foreground">
                                Weights, daily caps and minimum gaps are set per number on the{' '}
                                {telephonyConfigurationId ? (
                                    <Link
                                        href={`/telephony-configurations/${telephonyConfigurationId}`}
                                        className="underline font-medium"
                                    >
                                        telephony configuration
                                    </Link>
                                ) : 'telephony configuration'}{' '}
                                page.
                            </p>
                        </div>

                        <div className="space-y-2">
                            <div className="flex items-center justify-between">
                                <span className="text-sm">Use a different number on retry</span>
                                <Switch
                                    checked={settings.avoid_previous_on_retry}
                                    onCheckedChange={(on) => update({
                                        avoid_previous_on_retry: on,
                                        ...(on ? { sticky_per_customer: false } : {}),
                                    })}
                                />
                            </div>
                            <div className="flex items-center justify-between">
                                <span className="text-sm">Keep the same number per customer</span>
                                <Switch
                                    checked={settings.sticky_per_customer}
                                    onCheckedChange={(on) => update({
                                        sticky_per_customer: on,
                                        ...(on ? { avoid_previous_on_retry: false } : {}),
                                    })}
                                />
                            </div>
                        </div>

                        {activeNumbers.length > 0 && (
                            <div className="space-y-2">
                                <Label>Numbers to use</Label>
                                <p className="text-sm text-muted-foreground">
                                    Leave all unticked to rotate across every active number.
                                </p>
                                <div className="max-h-48 space-y-2 overflow-y-auto">
                                    {activeNumbers.map((n) => (
                                        <label key={n.id} className="flex items-center gap-2 text-sm">
                                            <Checkbox
                                                checked={chosen.has(n.id)}
                                                onCheckedChange={(c) => toggleNumber(n.id, c === true)}
                                            />
                                            <span className="font-mono">{n.address}</span>
                                            {n.label && <span className="text-muted-foreground">{n.label}</span>}
                                            {settings.strategy === 'weighted_round_robin' && (
                                                <span className="text-muted-foreground">· weight {n.rotation.weight}</span>
                                            )}
                                            {n.rotation.daily_cap != null && (
                                                <span className="text-muted-foreground">· cap {n.rotation.daily_cap}/day</span>
                                            )}
                                        </label>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
}
