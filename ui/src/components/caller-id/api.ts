// Caller-ID rotation API (fork-owned, datasutram).
//
// Hand-typed on purpose: these endpoints are not part of upstream's OpenAPI
// spec, so keeping them out of the generated client (src/client/*.gen.ts)
// means upstream merges never conflict on them.

import { client } from '@/client/client.gen';

export type RotationStrategy = 'round_robin' | 'weighted_round_robin';

export interface HealthSettings {
    enabled: boolean;
    min_attempts: number;
    window_hours: number;
    min_answer_rate: number;
    cooldown_minutes: number;
}

export interface CampaignRotationSettings {
    enabled: boolean;
    strategy: RotationStrategy;
    avoid_previous_on_retry: boolean;
    sticky_per_customer: boolean;
    number_ids: number[] | null;
    health: HealthSettings;
}

export type RotationSettings = CampaignRotationSettings;

export interface CallerIdStatsRow {
    id: number;
    address: string;
    label: string | null;
    is_active: boolean;
    attempts: number;
    answered: number;
    connected: number;
    voicemail: number;
    busy: number;
    no_answer: number;
    failed: number;
    answer_rate: number | null;
    avg_duration_seconds: number | null;
    used_today: number;
    daily_cap: number | null;
    paused_until: string | null;
    paused_answer_rate: number | null;
}

export interface CallerIdStats {
    window_hours: number;
    numbers: CallerIdStatsRow[];
}

export interface ApiCallRotation {
    telephony_configuration_id: number;
    settings: RotationSettings;
}

export const DEFAULT_HEALTH: HealthSettings = {
    enabled: false,
    min_attempts: 50,
    window_hours: 24,
    min_answer_rate: 0.05,
    cooldown_minutes: 360,
};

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
    health: DEFAULT_HEALTH,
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

export function getCallerIdStats(configId: number, windowHours = 24, accessToken?: string) {
    return client.get<{ 200: CallerIdStats }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/stats`,
        query: { window_hours: windowHours },
        headers: auth(accessToken),
    });
}

export function resumeCallerIdNumber(configId: number, numberId: number, accessToken?: string) {
    return client.delete<{ 200: { enabled: boolean } }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/numbers/${numberId}/pause`,
        headers: auth(accessToken),
    });
}

export function getApiCallRotation(configId: number, accessToken?: string) {
    return client.get<{ 200: ApiCallRotation }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/api-calls`,
        headers: auth(accessToken),
    });
}

export function updateApiCallRotation(
    configId: number,
    body: RotationSettings,
    accessToken?: string,
) {
    return client.put<{ 200: ApiCallRotation }, unknown, false>({
        url: `${BASE}/telephony-configurations/${configId}/api-calls`,
        body,
        headers: { ...JSON_HEADERS, ...auth(accessToken) },
    });
}
