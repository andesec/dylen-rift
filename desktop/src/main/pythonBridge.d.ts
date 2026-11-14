import { BrowserWindow } from 'electron';
export declare class PythonBridge {
    private process;
    private window;
    private isAlive;
    private generation;
    private cachedEvents;
    constructor(window: BrowserWindow);
    replayCachedEvents(): void;
    start(): void;
    send(payload: Record<string, unknown>): void;
    kill(): void;
}
