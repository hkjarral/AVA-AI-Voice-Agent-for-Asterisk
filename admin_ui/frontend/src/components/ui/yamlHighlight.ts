import { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api.js';
import 'monaco-editor/esm/vs/basic-languages/yaml/yaml.contribution.js';
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker.js?worker';

// The YAML editor is the only Monaco consumer in the application.
self.MonacoEnvironment = { getWorker: () => new EditorWorker() };
loader.config({ monaco });
