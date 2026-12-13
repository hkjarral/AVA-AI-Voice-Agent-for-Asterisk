import { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api.js';
import 'monaco-editor/esm/vs/basic-languages/yaml/yaml.contribution.js';
import 'monaco-editor/esm/vs/basic-languages/html/html.contribution.js';
import 'monaco-editor/esm/vs/language/html/monaco.contribution.js';
import HtmlWorker from 'monaco-editor/esm/vs/language/html/html.worker.js?worker';
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker.js?worker';

// Configure the shared loader before either editor mounts, including when
// the email template opens first. Never initialize Monaco from the CDN.
self.MonacoEnvironment = {
    getWorker: (_, label) => label === 'html' ? new HtmlWorker() : new EditorWorker(),
};
loader.config({ monaco });
