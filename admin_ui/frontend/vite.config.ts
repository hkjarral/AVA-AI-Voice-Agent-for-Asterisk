import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import tailwindcss from 'tailwindcss'
import autoprefixer from 'autoprefixer'

// https://vitejs.dev/config/
export default defineConfig({
    plugins: [
        react(),
        {
            name: 'ava-bot-operator-guide',
            resolveId(id) {
                if (id === 'virtual:ava-bot-guide') return '\0' + id;
            },
            load(id) {
                if (id !== '\0virtual:ava-bot-guide') return;
                const manual = path.resolve(__dirname, '../../docs/ava-bot.md');
                this.addWatchFile(manual);
                return 'export default ' + JSON.stringify(readFileSync(manual, 'utf8'));
            },
        },
    ],
    // Vitest: globals enables @testing-library/react's automatic afterEach
    // cleanup (so portal-rendered dialogs don't leak across component tests).
    test: {
        globals: true,
        // Node 25+ stubs global.localStorage without .clear(); patch it with
        // the real jsdom Storage in all jsdom-environment tests.
        // Global setupFiles: the shim self-guards on `typeof window`, so it only
        // patches storage in jsdom-environment tests; node-env tests are untouched.
        setupFiles: ['./src/setupTests.ts'],
        // The full suite runs several times slower on CI runners than one file locally.
        testTimeout: 15_000,
    },
    css: {
        postcss: {
            plugins: [
                tailwindcss,
                autoprefixer,
            ],
        },
    },
    resolve: {
        alias: {
            "@": path.resolve(__dirname, "./src"),
        },
    },
    build: {
        rolldownOptions: {
            output: {
                codeSplitting: {
                    groups: [
                        { name: 'router', test: /node_modules\/react-router(?:-dom)?\//, priority: 30 },
                        { name: 'react', test: /node_modules\/(?:react|react-dom|scheduler)\//, priority: 20 },
                        { name: 'editor', test: /node_modules\/@monaco-editor\// },
                    ],
                },
            },
        },
    },
    server: {
        proxy: {
            '^/api/agents/(?:[^/]+/)?test/audio$': {
                target: 'http://localhost:8000',
                ws: true,
                changeOrigin: false,
            },
            '/api': {
                target: 'http://localhost:8000',
                changeOrigin: true,
            }
        }
    }
})
