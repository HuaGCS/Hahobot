import { constants } from 'node:fs';
import { mkdir, open, realpath, writeFile } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { randomUUID } from 'node:crypto';

function isChild(root: string, file: string): boolean {
  const path = relative(root, file);
  return path !== '' && path !== '..' && !path.startsWith('..' + sep) && !isAbsolute(path);
}

export function outboundMediaRoots(authDir: string, setting?: string): string[] {
  if (setting === undefined) return [resolve(authDir, '..', 'workspace', 'out')];
  const roots: unknown = JSON.parse(setting);
  if (!Array.isArray(roots) || !roots.every(root => typeof root === 'string' && isAbsolute(root))) {
    throw new Error('BRIDGE_MEDIA_ROOTS must be a JSON array of absolute directories');
  }
  return roots.map(root => resolve(root));
}

export async function writeInboundMedia(
  authDir: string, buffer: Buffer, mimetype?: string, fileName?: string,
): Promise<string> {
  const mediaDir = join(await realpath(dirname(resolve(authDir))), 'media');
  await mkdir(mediaDir, { recursive: true });
  if (await realpath(mediaDir) !== mediaDir) throw new Error('Invalid inbound media directory');

  const leaf = basename((fileName || '').replace(/\\/g, '/'))
    .replace(/[^\p{L}\p{M}\p{N}.() _-]/gu, '_').replace(/\.{2,}/g, '_').trim();
  const name = Buffer.from(leaf).subarray(0, 200).toString('utf8').replace(/[\uFFFD. ]+$/u, '');
  const mime = (mimetype || '').split(';')[0].trim();
  const ext = /^[a-z0-9-]+\/([a-z0-9]{1,16})$/i.exec(mime)?.[1] || 'bin';
  const target = resolve(mediaDir, `wa_${randomUUID()}${name ? '_' + name : '.' + ext}`);
  if (!isChild(mediaDir, target)) throw new Error('Invalid inbound attachment name');
  await writeFile(target, buffer, { flag: 'wx', mode: 0o600 });
  return target;
}

export async function readOutboundMedia(filePath: string, roots: string[]): Promise<Buffer> {
  if (!isAbsolute(filePath)) throw new Error('Media path is outside delivery roots');
  // A configured workspace may be a symlink. Anchor at its real path while keeping
  // the delivery directory itself inside that workspace.
  const matches: string[] = [];
  const requested = resolve(filePath);
  for (const root of roots) {
    let parent: string;
    try {
      parent = await realpath(dirname(root));
    } catch {
      continue;
    }
    const physicalRoot = join(parent, basename(root));
    if (isChild(root, requested) || isChild(physicalRoot, requested)) matches.push(physicalRoot);
  }
  if (!matches.length) throw new Error('Media path is outside delivery roots');
  const path = await realpath(filePath);
  if (!matches.some(root => isChild(root, path))) throw new Error('Media path is outside delivery roots');
  const file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    if (!(await file.stat()).isFile()) throw new Error('Expected a regular media file');
    return await file.readFile();
  } finally {
    await file.close();
  }
}
