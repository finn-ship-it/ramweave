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
