import js from '@eslint/js';
import { defineConfig } from 'eslint/config';
import prettier from 'eslint-config-prettier';
import react from 'eslint-plugin-react';
import hooks from 'eslint-plugin-react-hooks';
import refresh from 'eslint-plugin-react-refresh';
import globals from 'globals';
import tseslint from 'typescript-eslint';

export default defineConfig({
    files: ['src/**/*.{js,jsx,ts,tsx}'],
    extends: [
        js.configs.recommended,
        tseslint.configs.recommended,
        react.configs.flat.recommended,
        react.configs.flat['jsx-runtime'],
        prettier,
    ],
    languageOptions: { globals: globals.browser },
    plugins: { 'react-hooks': hooks, 'react-refresh': refresh },
    settings: { react: { version: 'detect' } },
    rules: {
        ...hooks.configs.recommended.rules,
        // Preserve the existing checks across the ESLint 9 preset changes.
        'no-class-assign': 'error',
        'no-inner-declarations': 'error',
        'no-with': 'error',
        'no-constant-condition': ['error', { checkLoops: 'all' }],
        // The new expression check allows a conditional only when both branches act.
        '@typescript-eslint/no-unused-expressions': ['error', { allowTernary: true }],
        '@typescript-eslint/no-explicit-any': 'warn', // Allow any but warn
        '@typescript-eslint/no-unused-vars': ['warn', { argsIgnorePattern: '^_' }],
        'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
        'react/prop-types': 'off', // TypeScript handles this
        'react/no-unescaped-entities': 'warn',
        'no-console': ['warn', { allow: ['warn', 'error'] }],
    },
});
