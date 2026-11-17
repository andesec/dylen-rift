export interface EngineEnvelope {
    event: string;
    data: Record<string, unknown>;
}
export declare class TerminalState {
    private readonly jobs;
    apply(envelope: EngineEnvelope): Promise<EngineEnvelope | null>;
    resize(jobId: string, generation: string, rows: number, cols: number): void;
    dispose(): void;
    private applyWorkspace;
    private ensure;
}
