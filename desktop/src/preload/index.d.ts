export interface DylenAPI {
    sendToEngine: (payload: Record<string, unknown>) => void;
    onEngineEvent: (callback: (event: {
        event: string;
        data: Record<string, unknown>;
    }) => void) => () => void;
}
