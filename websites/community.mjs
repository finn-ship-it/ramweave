// Only aggregate public activity is read. Private mesh participants never report here.
import releaseReadings from './community-readings.mjs';

const repo = 'https://api.github.com/repos/finn-ship-it/ramweave';
const contributors = repo + '/contributors';
const publicIssueId = 6854982707;
const cacheRoot = 'https://ramweave.com/api/community/observations-v3/';
const hour = 3600;
const fiveMinutes = 300;
const retained = 30 * 24 * hour;

function githubGet(fetcher, url) {
  return fetcher(url, {
    headers: {Accept: 'application/vnd.github+json', 'User-Agent': 'RamWeave-public-journal'},
    redirect: 'manual', signal: AbortSignal.timeout(4000)
  });
}

function httpFailure(response) {
  const error = new Error('Unexpected GitHub status');
  const retry = response.headers.get('Retry-After');
  const exhausted = response.headers.get('X-RateLimit-Remaining') === '0';
  if (response.status === 429 || (response.status === 403 && (retry || exhausted))) {
    error.reason = 'rate_limited';
    const rawReset = exhausted ? Number(response.headers.get('X-RateLimit-Reset')) * 1000 : 0;
    const retryAt = retry && /^\d+$/.test(retry) ? Date.now() + Number(retry) * 1000 : Date.parse(retry);
    error.retryAt = Math.max(Number.isFinite(rawReset) ? rawReset : 0, Number.isFinite(retryAt) ? retryAt : 0);
  } else {
    error.reason = 'http_' + response.status;
  }
  return error;
}

function invalidReading() {
  return Object.assign(new Error('Unexpected GitHub data'), {reason:'invalid_response'});
}

export async function volunteerCount(fetcher = fetch) {
  const response = await githubGet(fetcher, repo + '/issues/1');
  if (response.status !== 200) throw httpFailure(response);
  const issue = await response.json();
  const count = issue?.reactions?.['+1'];
  if (issue?.id !== publicIssueId || issue.number !== 1 || !Number.isSafeInteger(count) || count < 0) {
    throw invalidReading();
  }
  return count;
}

export async function githubCount(fetcher = fetch) {
  const url = new URL(contributors);
  url.searchParams.set('per_page', '1');
  const response = await githubGet(fetcher, url.href);
  if (response.status === 204) return 0;
  if (response.status !== 200) throw httpFailure(response);
  const page = await response.json();
  if (!Array.isArray(page) || page.length > 1 || (page.length && typeof page[0]?.login !== 'string')) {
    throw invalidReading();
  }
  const links = response.headers.get('Link') || '';
  const last = links.match(/<([^>]+)>;\s*rel="last"/);
  if (!last) {
    if (links.includes('rel="next"')) throw invalidReading();
    return page.length;
  }
  const target = new URL(last[1]);
  const count = Number(target.searchParams.get('page'));
  if (target.origin !== url.origin || target.pathname !== url.pathname ||
      target.searchParams.get('per_page') !== '1' || !Number.isSafeInteger(count) || count < 1 || page.length !== 1) {
    throw invalidReading();
  }
  return count;
}

const metrics = {github_contributors:githubCount, volunteer_pledges:volunteerCount};

async function readCache(cache, key) {
  try { return await (await cache?.match(key))?.json(); } catch { return null; }
}

async function storeCache(cache, key, value, seconds) {
  try {
    await cache?.put(key, Response.json(value, {headers:{'Cache-Control':'public, max-age=' + seconds}}));
  } catch { /* A missing edge cache cannot invalidate a verified reading. */ }
}

function newestReading(...values) {
  return values.filter(value => value && Number.isSafeInteger(value.count) && value.count >= 0 &&
    typeof value.as_of === 'string' && Number.isFinite(Date.parse(value.as_of)))
    .sort((a,b) => Date.parse(b.as_of) - Date.parse(a.as_of))[0];
}

async function observe(name, fetcher, cache, seed, now) {
  const readingKey = cacheRoot + name + '/last-verified';
  const retryKey = cacheRoot + name + '/refresh';
  const [stored, priorCheck] = await Promise.all([readCache(cache, readingKey), readCache(cache, retryKey)]);
  let reading = newestReading(stored, seed);
  let check = priorCheck;
  if (!(check?.after > now) || (check.status === 'ok' && reading?.as_of !== check.verifiedAt)) {
    try {
      reading = {count:await metrics[name](fetcher), as_of:new Date(now).toISOString()};
      await storeCache(cache, readingKey, reading, retained);
      check = {status:'ok', verifiedAt:reading.as_of, after:now + hour * 1000};
    } catch (error) {
      // Failure may update the retry window, never the last good reading.
      reading = newestReading(reading, await readCache(cache, readingKey));
      const timeout = ['TimeoutError','AbortError'].includes(error?.name);
      const reason = error?.reason || (timeout ? 'timeout' : 'upstream_error');
      check = {status:reason, after:Math.max(now + fiveMinutes * 1000, (error?.retryAt || 0) + 1000)};
    }
    await storeCache(cache, retryKey, check, Math.ceil((check.after - now) / 1000));
  }
  return {
    count: reading?.count ?? null,
    as_of: reading?.as_of ?? null,
    source: !reading ? 'unavailable' : check.status === 'ok' ? 'github' : 'last_verified',
    refresh_status: check.status,
    next_check_after: new Date(check.after).toISOString()
  };
}

export async function communityResponse(request, env, fetcher = fetch, cache = globalThis.caches?.default,
  seed = releaseReadings, now = Date.now()) {
  const [authors, volunteers] = await Promise.all(
    Object.keys(metrics).map(name => observe(name, fetcher, cache, seed[name], now))
  );
  const dates = [authors.as_of, volunteers.as_of].filter(Boolean).sort();
  const payload = {
    github_contributors:authors.count, volunteer_pledges:volunteers.count, as_of:dates[0] ?? null,
    observations:{github_contributors:authors, volunteer_pledges:volunteers}
  };
  return new Response(request.method === 'HEAD' ? null : JSON.stringify(payload), {
    headers:{'Content-Type':'application/json; charset=utf-8', 'Cache-Control':'no-store'}
  });
}
