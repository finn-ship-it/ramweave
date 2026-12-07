import test from 'node:test';
import assert from 'node:assert/strict';
import {githubCount, communityResponse} from '../community.mjs';
import releaseReadings from '../community-readings.mjs';

const base = 'https://api.github.com/repos/finn-ship-it/ramweave/contributors';
const request = new Request('https://oar.fish/api/community', {headers:{Cookie:'test-only=1'}});
const clock = Date.parse('2026-12-08T12:00:00Z');
const issue = (n, id = 6854982707) => Response.json({id,number:1,reactions:{'+1':n}});
const fakeCache = () => {
  const map = new Map();
  return {match:key => map.get(key)?.clone(), put:(key,value) => map.set(key,value)};
};
const call = async (fetcher, cache = null, seed = {}, now = clock) =>
  (await communityResponse(request, {}, fetcher, cache, seed, now)).json();

test('GitHub contributors distinguish an empty repository, single page and paginated authors', async () => {
  assert.equal(await githubCount(async () => new Response(null, {status:204})), 0);
  assert.equal(await githubCount(async () => Response.json([{login:'owner'}])), 1);
  assert.equal(await githubCount(async () => Response.json([{login:'owner'}],
    {headers:{Link:'<' + base + '?per_page=1&page=37>; rel="last"'}})), 37);
});

test('an unreachable source with no verified observation is unavailable, including the date', async () => {
  const offline = async (_url, options) => {
    assert.equal(new Headers(options.headers).has('cookie'),false);
    assert.equal(options.redirect,'manual');
    return new Response(null,{status:503});
  };
  const data = await call(offline);
  assert.equal(data.github_contributors,null);
  assert.equal(data.volunteer_pledges,null);
  assert.equal(data.as_of,null);
  assert.equal(data.observations.volunteer_pledges.source,'unavailable');
  assert.equal(data.observations.volunteer_pledges.refresh_status,'http_503');
  const head = await communityResponse(new Request(request.url,{method:'HEAD'}), {}, offline, null, {});
  assert.equal(await head.text(),'');
});

test('independent verified zeroes and newer API values survive an upstream failure', async () => {
  const cache = fakeCache();
  let calls = 0;
  const online = async url => {
    calls++;
    return url.includes('/issues/') ? issue(0) : Response.json([{login:'author'}]);
  };
  const seed = {
    github_contributors:{count:0,as_of:'2026-12-07T10:30:00Z'},
    volunteer_pledges:{count:2,as_of:'2026-12-07T11:30:00Z'}
  };
  const first = await call(online, cache, seed);
  assert.equal(first.github_contributors,1);
  assert.equal(first.volunteer_pledges,0);
  assert.equal(first.observations.github_contributors.source,'github');
  const cached = await call(online, cache, seed, clock + 3000);
  assert.deepEqual(cached,first);
  assert.equal(calls,2);

  const reset = clock + 3 * 3600000;
  const mixed = async url => url.includes('/issues/') ? issue(1) : new Response(null,{status:403,headers:{
    'X-RateLimit-Remaining':'0','X-RateLimit-Reset':String(reset / 1000)
  }});
  const after = await call(mixed, cache, seed, clock + 3600001);
  assert.equal(after.github_contributors,1);
  assert.equal(after.volunteer_pledges,1);
  assert.equal(after.observations.github_contributors.as_of,first.observations.github_contributors.as_of);
  assert.equal(after.observations.github_contributors.source,'last_verified');
  assert.equal(after.observations.github_contributors.refresh_status,'rate_limited');
  assert.equal(Date.parse(after.observations.github_contributors.next_check_after),reset + 1000);
  assert.equal(after.observations.volunteer_pledges.source,'github');
  assert.notEqual(after.observations.github_contributors.as_of,after.observations.volunteer_pledges.as_of);
  assert.equal(after.as_of,first.as_of);
  const waiting = await call(() => assert.fail('should honour retry windows'), cache, seed, clock + 3610000);
  assert.deepEqual(waiting,after);
  const recovered = await call(online, cache, seed, reset + 1001);
  assert.equal(recovered.observations.github_contributors.source,'github');
  assert.equal(recovered.observations.github_contributors.refresh_status,'ok');
  assert.equal(calls,4);
});

test('a frozen release reading is explicitly labelled and its date is never advanced on failure', async () => {
  const fallback = await call(async () => new Response(null,{status:502}), fakeCache(), releaseReadings);
  for (const [name, reading] of Object.entries(releaseReadings)) {
    assert.equal(fallback[name],reading.count);
    assert.equal(fallback.observations[name].as_of,reading.as_of);
    assert.equal(fallback.observations[name].source,'last_verified');
  }
  assert.equal(Object.keys(releaseReadings).length,2);
});

test('unknown participation never replaces a verified author count or reads another issue', async () => {
  const data = await call(async url => url.includes('/issues/') ? issue(10,123) : Response.json([]));
  assert.equal(data.github_contributors,0);
  assert.equal(data.volunteer_pledges,null);
  assert.equal(data.observations.volunteer_pledges.refresh_status,'invalid_response');
});

const snapshotURL = 'https://raw.githubusercontent.com/finn-ship-it/ramweave/community-activity/snapshot.json';
const localSeed = {
  github_contributors:{count:1, as_of:'2026-12-07T11:00:00Z'},
  volunteer_pledges:{count:0, as_of:'2026-12-07T11:00:00Z'}
};

test('one fixed CDN request supplies both failed fields and stays cached across visits', async () => {
  const cache = fakeCache();
  const requests = [];
  const published = {
    github_contributors:{count:2,as_of:'2026-12-08T10:30:00+00:00'},
    volunteer_pledges:{count:0,as_of:'2026-12-08T10:00:00.123456Z'}
  };
  const fetcher = async (url, options) => {
    requests.push(url);
    if (url !== snapshotURL) return new Response(null,{status:503});
    assert.equal(options.redirect,'manual');
    assert.equal(new Headers(options.headers).has('Cookie'),false);
    return Response.json(published);
  };
  const first = await call(fetcher,cache,localSeed);
  for (const name of Object.keys(published)) {
    assert.equal(first[name],published[name].count);
    assert.equal(first.observations[name].as_of,published[name].as_of);
    assert.equal(first.observations[name].source,'github_snapshot');
    assert.equal(first.observations[name].refresh_status,'http_503');
  }
  assert.equal(first.as_of,published.volunteer_pledges.as_of);
  assert.equal(requests.filter(url => url === snapshotURL).length,1);
  const second = await call(fetcher,cache,localSeed,clock + 40_000);
  assert.deepEqual(second,first);
  assert.equal(requests.length,3);
});

test('a successful REST check skips the snapshot; a partial failure uses only the valid newer row', async () => {
  let cdn = 0;
  const healthy = async url => {
    if (url === snapshotURL) cdn++;
    return url.includes('/issues/') ? issue(5) : Response.json([{login:'real'}]);
  };
  const live = await call(healthy,fakeCache(),localSeed);
  assert.equal(cdn,0);
  assert.equal(live.volunteer_pledges,5);
  const mixed = async url => {
    if (url.includes('/issues/')) return issue(0);
    if (url === snapshotURL) return Response.json({
      github_contributors:{count:4,as_of:'2026-12-08T11:00:00Z'},
      volunteer_pledges:{count:99,as_of:'2026-12-08T11:30:00Z'}
    });
    return new Response(null,{status:429});
  };
  const result = await call(mixed,fakeCache(),localSeed);
  assert.equal(result.github_contributors,4);
  assert.equal(result.observations.github_contributors.source,'github_snapshot');
  assert.equal(result.volunteer_pledges,0);
  assert.equal(result.observations.volunteer_pledges.source,'github');
});

test('malformed, older, equal-date conflicting and future snapshot rows cannot displace verified data', async () => {
  for (const invalid of [
    {count:12,as_of:'2026-12-08T12:00:01Z'}, {count:1,as_of:'2026-02-30T01:00:00Z'},
    {count:-1,as_of:'2026-12-08T11:00:00Z'}, {count:'3',as_of:'2026-12-08T11:00:00Z'},
    {count:3,as_of:'not a timestamp'}, {count:7,as_of:'2026-12-07T10:00:00Z'},
    {count:6,as_of:localSeed.github_contributors.as_of}
  ]) {
    const result = await call(async url => url === snapshotURL ? Response.json({
      github_contributors:invalid, volunteer_pledges:{count:8,as_of:'2026-12-08T10:00:00Z'}
    }) : new Response(null,{status:503}),fakeCache(),localSeed);
    assert.equal(result.github_contributors,1);
    assert.equal(result.observations.github_contributors.source,'last_verified');
    assert.equal(result.volunteer_pledges,8);
    assert.equal(result.observations.volunteer_pledges.source,'github_snapshot');
  }
});

test('a later broken snapshot keeps the cached verified rows and their original dates', async () => {
  const cache = fakeCache();
  let cdn = 0;
  const fetcher = async url => {
    if (url !== snapshotURL) return new Response(null,{status:503});
    cdn++;
    return cdn === 1 ? Response.json({
      github_contributors:{count:9,as_of:'2026-12-08T09:30:00Z'}
    }) : new Response('invalid JSON');
  };
  const first = await call(fetcher,cache,localSeed);
  const second = await call(fetcher,cache,localSeed,clock + 301_000);
  assert.equal(cdn,2);
  assert.equal(first.github_contributors,9);
  assert.equal(second.github_contributors,9);
  assert.equal(second.observations.github_contributors.as_of,first.observations.github_contributors.as_of);
  assert.equal(second.observations.github_contributors.source,'github_snapshot');
  assert.equal(second.volunteer_pledges,0);
  assert.equal(second.observations.volunteer_pledges.source,'last_verified');
});

test('overlapping cold requests share the snapshot retry without passing I/O across requests', async () => {
  const cache = fakeCache();
  let release, started, reads = 0;
  const waiting = new Promise(resolve => { started = resolve; });
  const fetcher = async url => {
    if (url !== snapshotURL) return new Response(null,{status:503});
    reads++;
    started();
    await new Promise(resolve => { release = resolve; });
    return Response.json({github_contributors:{count:8,as_of:'2026-12-08T11:00:00Z'}});
  };
  const first = call(fetcher,cache,localSeed);
  await waiting;
  const second = await call(fetcher,cache,localSeed);
  assert.equal(second.github_contributors,1);
  release();
  assert.equal((await first).github_contributors,8);
  assert.equal((await call(fetcher,cache,localSeed)).github_contributors,8);
  assert.equal(reads,1);
});
