import { BrowserWindow } from 'electron';
import type { EngineEnvelope } from './terminalState';
export interface TrustedDecisionRequest {
    challenge_id: string;
    digest: string;
    title: string;
    message: string;
    detail?: string;
    choices: Array<{
        key: string;
        label: string;
    }>;
    cancel_key: string;
}
export declare class PythonBridge {
    private process;
    private window;
    private isAlive;
    private generation;
    private cachedEvents;
    private onTrustedDecision;
    private onEngineEvent;
    private eventQueue;
    private decisionQueue;
    constructor(window: BrowserWindow, onTrustedDecision: (request: TrustedDecisionRequest) => Promise<string>, onEngineEvent: (event: EngineEnvelope) => Promise<EngineEnvelope | null>);
    replayCachedEvents(): void;
    start(): void;
    send(payload: Record<string, unknown>): void;
    kill(): void;
}
