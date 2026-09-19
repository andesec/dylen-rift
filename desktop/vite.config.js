import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import electron from 'vite-plugin-electron';
import renderer from 'vite-plugin-electron-renderer';
import { resolve } from 'path';
export default defineConfig({
    root: resolve(__dirname, 'src/renderer'),
    plugins: [
        react(),
        electron([
            {
                entry: resolve(__dirname, 'src/main/index.ts'),
                onstart: function (options) {
                    options.startup();
                },
                vite: {
                    build: {
                        outDir: resolve(__dirname, 'out/main'),
                    },
                },
            },
            {
                onstart: function (options) {
                    options.reload();
                },
                vite: {
                    build: {
                        outDir: resolve(__dirname, 'out/preload'),
                        emptyOutDir: true,
                        rollupOptions: {
                            input: resolve(__dirname, 'src/preload/index.ts'),
                            output: {
                                format: 'cjs',
                                inlineDynamicImports: true,
                                entryFileNames: 'index.cjs',
                            },
                        },
                    },
                },
            },
        ]),
        renderer(),
    ],
    build: {
        outDir: resolve(__dirname, 'out/renderer'),
        emptyOutDir: true,
    },
    server: {
        port: 5173,
        strictPort: true,
    },
});
