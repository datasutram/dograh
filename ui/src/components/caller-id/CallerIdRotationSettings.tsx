"use client";

// Caller-ID rotation toggle for the campaign create / edit pages
// (fork-owned, datasutram). Renders nothing when the server has rotation
// switched off, so an upstream-only deployment looks unchanged.

import { type Ref, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';

import { Label } from '@/components/ui/label';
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
    updateCampaignRotation,
} from './api';
import RotationOptions from './RotationOptions';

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
    const poolSize = settings.number_ids
        ? activeNumbers.filter((n) => settings.number_ids?.includes(n.id)).length
        : activeNumbers.length;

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
                    <RotationOptions
                        idPrefix="campaign-caller-id"
                        settings={settings}
                        onChange={update}
                        numbers={numbers}
                        telephonyConfigurationId={telephonyConfigurationId}
                        repeatLabel="Use a different number on retry"
                    />
                )}
            </div>
        </div>
    );
}
