// Artifact preview helpers, kept out of the component so they can be unit tested.
//
// The workbench used to build a code block by wrapping file content in a
// three-backtick fence. Any source file containing its own fence closed the
// block early and the rest was rendered as Markdown (issue #10), so the fence is
// now sized from the content, and non-text artifacts are refused instead of
// being decoded as text.

export const PREVIEW_MAX_CHARS = 200_000;

export type PreviewKind = 'markdown' | 'code' | 'binary';

const MARKDOWN_NAME = /\.(?:md|markdown)$/i;

const BINARY_NAME =
  /\.(?:png|jpe?g|gif|webp|avif|ico|bmp|tiff?|pdf|zip|gz|tgz|bz2|xz|7z|rar|tar|whl|egg|jar|war|class|so|dylib|dll|exe|bin|dat|db|sqlite3?|parquet|npy|npz|pkl|pickle|h5|onnx|safetensors|mp3|mp4|m4a|mov|avi|mkv|webm|wav|flac|ogg|woff2?|ttf|otf|eot)$/i;

const TEXT_NAME =
  /\.(?:txt|text|log|json|jsonl|ndjson|ya?ml|toml|ini|cfg|conf|env|csv|tsv|xml|html?|css|scss|less|mdx|py|pyi|ipynb|ts|tsx|mts|js|jsx|mjs|cjs|sh|bash|zsh|fish|sql|go|rs|java|kt|kts|scala|c|h|cpp|hpp|cc|cxx|cs|rb|php|swift|m|mm|lua|pl|r|jl|ex|exs|erl|hs|clj|vue|svelte|astro|proto|graphql|gql|diff|patch|makefile|dockerfile|gitignore|gitattributes|editorconfig|lock)$/i;

const LANGUAGE_BY_EXTENSION: Record<string, string> = {
  py: 'python', pyi: 'python', ts: 'typescript', tsx: 'tsx', js: 'javascript',
  jsx: 'jsx', mjs: 'javascript', cjs: 'javascript', sh: 'bash', bash: 'bash',
  yml: 'yaml', yaml: 'yaml', json: 'json', jsonl: 'json', md: 'markdown',
  html: 'html', htm: 'html', css: 'css', scss: 'scss', sql: 'sql', go: 'go',
  rs: 'rust', java: 'java', kt: 'kotlin', c: 'c', h: 'c', cpp: 'cpp',
  hpp: 'cpp', cs: 'csharp', rb: 'ruby', php: 'php', swift: 'swift', xml: 'xml',
  toml: 'toml', ini: 'ini', diff: 'diff', patch: 'diff', proto: 'protobuf',
  dockerfile: 'dockerfile', makefile: 'makefile', txt: 'text', log: 'text',
};

/** How an artifact should be shown: rendered, fenced as code, or not at all. */
export function previewKind(name: string, mimeType: string): PreviewKind {
  if (MARKDOWN_NAME.test(name)) return 'markdown';
  if (BINARY_NAME.test(name)) return 'binary';

  const mime = (mimeType ?? '').trim().toLowerCase();
  if (mime.startsWith('image/') || mime.startsWith('audio/') || mime.startsWith('video/')) {
    return 'binary';
  }
  if (mime === 'text/markdown') return 'markdown';
  if (mime.startsWith('text/') || /^application\/[\w.+-]*(json|xml|yaml|javascript)/.test(mime)) {
    return 'code';
  }
  // application/octet-stream and anything unrecognised: trust the file name, and
  // refuse the preview when it says nothing — showing bytes as text is worse.
  return TEXT_NAME.test(name) ? 'code' : 'binary';
}

/** Fence language for syntax highlighting, empty when unknown. */
export function codeLanguage(name: string): string {
  const base = name.split('/').pop() ?? name;
  const lowered = base.toLowerCase();
  if (lowered === 'dockerfile') return LANGUAGE_BY_EXTENSION.dockerfile;
  if (lowered === 'makefile') return LANGUAGE_BY_EXTENSION.makefile;
  const ext = lowered.includes('.') ? lowered.slice(lowered.lastIndexOf('.') + 1) : '';
  return LANGUAGE_BY_EXTENSION[ext] ?? '';
}

/**
 * Wrap content in a backtick fence long enough to survive the content itself:
 * CommonMark closes a fence only on a run at least as long as the opening one.
 */
export function codeFence(content: string, language = ''): string {
  let longest = 0;
  for (const run of content.match(/`+/g) ?? []) {
    if (run.length > longest) longest = run.length;
  }
  const fence = '`'.repeat(Math.max(3, longest + 1));
  return `${fence}${language}\n${content}\n${fence}`;
}
