"use client";

// "Rotation: On/Off" badge for the campaign detail page (fork-owned,
// datasutram). Renders nothing when the server has rotation switched off.

import { useEffect, useState } from 'react';

import { Badge } from '@/components/ui/badge';
import { useAuth } from '@/lib/auth';

import { getCallerIdStatus, getCampaignRotation } from './api';

export default function CallerIdRotationBadge({ campaignId }: { campaignId: number }) {
    const { user, loading: authLoading, getAccessToken } = useAuth();
    const [enabled, setEnabled] = useState<boolean | null>(null);

    useEffect(() => {
        if (authLoading || !user || !campaignId) return;
        let cancelled = false;
        (async () => {
            const token = await getAccessToken();
            const status = await getCallerIdStatus(token);
            if (cancelled || status.error || !status.data?.enabled) return;
            const current = await getCampaignRotation(campaignId, token);
            if (!cancelled && current.data) setEnabled(current.data.settings.enabled);
        })();
        return () => { cancelled = true; };
    }, [authLoading, user, getAccessToken, campaignId]);

    if (enabled === null) return null;
    return (
        <Badge variant={enabled ? 'secondary' : 'outline'}>
            Rotation: {enabled ? 'On' : 'Off'}
        </Badge>
    );
}
