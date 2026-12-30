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
            name: 'verify-monaco-sanitizer',
            apply: 'build',
            generateBundle(_, bundle) {
                const modules = Object.values(bundle).flatMap(chunk =>
                    chunk.type === 'chunk' ? chunk.moduleIds : []);
                if (modules.some(id => id.includes('/monaco-editor/') && id.includes('/dompurify/'))
                    || !modules.some(id => id.includes('/node_modules/dompurify/dist/'))) {
                    this.error('Expected Monaco to use the installed DOMPurify package. Check the sanitizer alias.');
                }
            },
        },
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
    },
    css: {
        postcss: {
            plugins: [
                tailwindcss,
                autoprefixer,
            ],
        },
    },
    // Keep Monaco's relative sanitizer import visible to the alias during development.
    optimizeDeps: { exclude: ['monaco-editor'] },
    resolve: {
        alias: {
            // Monaco 0.55.0 embeds DOMPurify 3.2.7 even with an npm override.
            './dompurify/dompurify.js': 'dompurify',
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
            '^/openapi\\.json$': 'http://localhost:8000',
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
