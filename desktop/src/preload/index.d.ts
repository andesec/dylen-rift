export interface DylenAPI {
    sendToEngine: (payload: Record<string, unknown>) => void;
    onEngineEvent: (callback: (event: {
        event: string;
        data: Record<string, unknown>;
    }) => void) => () => void;
    onMenuAction?: (callback: (action: string) => void) => () => void;
    setThemeMode?: (isDark: boolean) => void;
}
