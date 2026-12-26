import { randomUUID } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';

// The owner nonce is checked again before release. Only recover a positively dead PID.
export function acquireLease(lock) {
  const guard = lock + '-recovery';
  const owner = `${process.pid}:${randomUUID()}`;
  mkdirSync(guard, { mode: 0o700 });
  try {
    if (existsSync(lock)) {
      if (!lstatSync(lock).isFile()) throw new Error('invalid lease');
      const pid = Number(readFileSync(lock, 'utf8').split(':')[0]);
      if (!Number.isSafeInteger(pid) || pid <= 0) throw new Error('invalid lease owner');
      try {
        process.kill(pid, 0);
        throw new Error('resource already in use');
      } catch (error) {
        if (error.code !== 'ESRCH') throw error;
      }
      unlinkSync(lock);
    }
    writeFileSync(lock, owner, { flag: 'wx', mode: 0o600 });
  } finally {
    rmdirSync(guard);
  }
  return () => {
    if (!lstatSync(lock).isFile() || readFileSync(lock, 'utf8') !== owner) {
      throw new Error('lease ownership changed');
    }
    return lock;
  };
}
