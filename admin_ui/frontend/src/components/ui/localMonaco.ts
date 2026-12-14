import { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor/editor';
import 'monaco-editor/features/register.all';
import 'monaco-editor/languages/definitions/yaml/register';
import 'monaco-editor/languages/definitions/html/register';
import 'monaco-editor/languages/features/html/register';
import HtmlWorker from 'monaco-editor/languages/features/html/html.worker.js?worker';
import EditorWorker from 'monaco-editor/editor/editor.worker.js?worker';

// Configure the shared loader before either editor mounts, including when
// the email template opens first. Never initialize Monaco from the CDN.
self.MonacoEnvironment = {
    getWorker: (_, label) => label === 'html' ? new HtmlWorker() : new EditorWorker(),
};
loader.config({ monaco });
