"use client";

// Options shown under a caller-ID rotation toggle (fork-owned, datasutram).
// Shared by the campaign toggle and the API-calls toggle.

import Link from 'next/link';

import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';

import type { CallerIdNumber, HealthSettings, RotationSettings, RotationStrategy } from './api';

interface RotationOptionsProps {
    idPrefix: string;
    settings: RotationSettings;
    onChange: (patch: Partial<RotationSettings>) => void;
    /** The configuration's numbers; inactive ones are not offered. */
    numbers: CallerIdNumber[];
    telephonyConfigurationId?: number | null;
    repeatLabel: string;
}

function toInt(value: string, fallback: number) {
    const parsed = parseInt(value);
    return Number.isNaN(parsed) ? fallback : parsed;
}

export default function RotationOptions({
    idPrefix,
    settings,
    onChange,
    numbers,
    telephonyConfigurationId,
    repeatLabel,
}: RotationOptionsProps) {
    const activeNumbers = numbers.filter((n) => n.is_active);
    const chosen = new Set(settings.number_ids ?? []);
    const health = settings.health;

    const toggleNumber = (id: number, checked: boolean) => {
        const next = new Set(chosen);
        if (checked) next.add(id); else next.delete(id);
        onChange({ number_ids: next.size ? Array.from(next).sort((a, b) => a - b) : null });
    };
    const setHealth = (patch: Partial<HealthSettings>) => onChange({ health: { ...health, ...patch } });

    return (
        <div className="space-y-4 pl-4 border-l-2 border-muted">
            <div className="space-y-2">
                <Label htmlFor={`${idPrefix}-strategy`}>Strategy</Label>
                <Select
                    value={settings.strategy}
                    onValueChange={(strategy) => onChange({ strategy: strategy as RotationStrategy })}
                >
                    <SelectTrigger id={`${idPrefix}-strategy`}>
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
                    <span className="text-sm">{repeatLabel}</span>
                    <Switch
                        checked={settings.avoid_previous_on_retry}
                        onCheckedChange={(on) => onChange({
                            avoid_previous_on_retry: on,
                            ...(on ? { sticky_per_customer: false } : {}),
                        })}
                    />
                </div>
                <div className="flex items-center justify-between">
                    <span className="text-sm">Keep the same number per customer</span>
                    <Switch
                        checked={settings.sticky_per_customer}
                        onCheckedChange={(on) => onChange({
                            sticky_per_customer: on,
                            ...(on ? { avoid_previous_on_retry: false } : {}),
                        })}
                    />
                </div>
            </div>

            <div className="space-y-3">
                <div className="flex items-center justify-between">
                    <div>
                        <span className="text-sm">Auto-pause low answer-rate numbers</span>
                        <p className="text-sm text-muted-foreground">
                            Skips numbers that look spam-flagged. If every number is paused, calls still go out.
                        </p>
                    </div>
                    <Switch
                        checked={health.enabled}
                        onCheckedChange={(enabled) => setHealth({ enabled })}
                    />
                </div>
                {health.enabled && (
                    <div className="grid grid-cols-2 gap-4">
                        <div className="space-y-2">
                            <Label htmlFor={`${idPrefix}-min-rate`}>Pause below answer rate (%)</Label>
                            <Input
                                id={`${idPrefix}-min-rate`}
                                type="number" min={0} max={100} step={0.5}
                                value={Math.round(health.min_answer_rate * 1000) / 10}
                                onChange={(e) => setHealth({
                                    min_answer_rate: Math.min(100, Math.max(0, parseFloat(e.target.value) || 0)) / 100,
                                })}
                            />
                        </div>
                        <div className="space-y-2">
                            <Label htmlFor={`${idPrefix}-min-attempts`}>After at least (calls)</Label>
                            <Input
                                id={`${idPrefix}-min-attempts`}
                                type="number" min={5}
                                value={health.min_attempts}
                                onChange={(e) => setHealth({ min_attempts: toInt(e.target.value, health.min_attempts) })}
                            />
                        </div>
                        <div className="space-y-2">
                            <Label htmlFor={`${idPrefix}-window`}>Look back (hours)</Label>
                            <Input
                                id={`${idPrefix}-window`}
                                type="number" min={1} max={168}
                                value={health.window_hours}
                                onChange={(e) => setHealth({ window_hours: toInt(e.target.value, health.window_hours) })}
                            />
                        </div>
                        <div className="space-y-2">
                            <Label htmlFor={`${idPrefix}-cooldown`}>Pause for (minutes)</Label>
                            <Input
                                id={`${idPrefix}-cooldown`}
                                type="number" min={5} max={10080}
                                value={health.cooldown_minutes}
                                onChange={(e) => setHealth({ cooldown_minutes: toInt(e.target.value, health.cooldown_minutes) })}
                            />
                        </div>
                    </div>
                )}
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
    );
}
