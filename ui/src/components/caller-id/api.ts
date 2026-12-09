// Caller-ID rotation API (fork-owned, datasutram).
//
// Hand-typed on purpose: these endpoints are not part of upstream's OpenAPI
// spec, so keeping them out of the generated client (src/client/*.gen.ts)
// means upstream merges never conflict on them.

import { client } from '@/client/client.gen';

export type RotationStrategy = 'round_robin' | 'weighted_round_robin';

export interface CampaignRotationSettings {
    enabled: boolean;
    strategy: RotationStrategy;
    avoid_previous_on_retry: boolean;
    sticky_per_customer: boolean;
    number_ids: number[] | null;
}

export interface NumberRotationSettings {
    weight: number;
    daily_cap: number | null;
    min_gap_seconds: number;
}

export interface CallerIdNumber {
    id: number;
    address: string;
    label: string | null;
    is_active: boolean;
    rotation: NumberRotationSettings;
    used_today: number;
}

export interface CampaignRotation {
    campaign_id: number;
    telephony_configuration_id: number | null;
    settings: CampaignRotationSettings;
}

export const DEFAULT_CAMPAIGN_ROTATION: CampaignRotationSettings = {
    enabled: false,
    strategy: 'round_robin',
    avoid_previous_on_retry: true,
    sticky_per_customer: false,
    number_ids: null,
};

const BASE = '/api/v1/caller-id';
const JSON_HEADERS = { 'Content-Type': 'application/json' };

function auth(accessToken?: string) {
    return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
}

export function getCallerIdStatus(accessToken?: string) {
    return client.get<{ 200: { enabled: boolean } }, unknown, false>({
        url: `${BASE}/status`,
        headers: auth(accessToken),
    });
}

export function listCallerIdNumbers(configId: number, accessToken?: string) {
    return client.get<{ 200: CallerIdNumber[] }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/numbers`,
        headers: auth(accessToken),
    });
}

export function updateCallerIdNumber(
    configId: number,
    numberId: number,
    body: NumberRotationSettings,
    accessToken?: string,
) {
    return client.put<{ 200: CallerIdNumber }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/numbers/${numberId}`,
        body,
        headers: { ...JSON_HEADERS, ...auth(accessToken) },
    });
}

export function getCampaignRotation(campaignId: number, accessToken?: string) {
    return client.get<{ 200: CampaignRotation }, unknown, false>({
        url: `${BASE}/campaigns/${campaignId}`,
        headers: auth(accessToken),
    });
}

export function updateCampaignRotation(
    campaignId: number,
    body: CampaignRotationSettings,
    accessToken?: string,
) {
    return client.put<{ 200: CampaignRotation }, unknown, false>({
        url: `${BASE}/campaigns/${campaignId}`,
        body,
        headers: { ...JSON_HEADERS, ...auth(accessToken) },
    });
}
