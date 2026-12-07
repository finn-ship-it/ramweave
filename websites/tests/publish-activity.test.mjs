import assert from 'node:assert/strict';
import test from 'node:test';
import {publishSnapshot} from '../publish-activity.mjs';

function fixture({parent = false, issueId = 6854982707, conflict = false} = {}) {
  const writes = [];
  async function fetcher(url, options) {
    const target = new URL(url);
    assert.equal(target.origin, 'https://api.github.com');
    assert.ok(target.pathname.startsWith('/repos/finn-ship-it/ramweave/'));
    assert.equal(options.headers.get('authorization'), 'Bearer test-only');
    assert.equal(options.redirect, 'manual');
    const path = target.pathname.replace('/repos/finn-ship-it/ramweave/', '');
    if (path === 'contributors') return Response.json([{login:'fixture-author'}]);
    if (path === 'issues/1') return Response.json({id:issueId, number:1, reactions:{'+1':0}});
    if (path === 'git/ref/heads/community-activity') {
      return parent ? Response.json({object:{sha:'parent'}}) : new Response(null, {status:404});
    }
    if (path === 'git/commits/parent') return Response.json({sha:'parent', tree:{sha:'prior-tree'}});
    const body = JSON.parse(options.body);
    writes.push({path, method:options.method, body});
    if (path === 'git/trees') return Response.json({sha:'new-tree'});
    if (path === 'git/commits') return Response.json({sha:'new-commit'});
    assert.match(path, /^git\/refs(?:\/heads\/community-activity)?$/);
    return conflict ? new Response(null, {status:422}) : Response.json({});
  }
  return {writes, fetcher};
}

test('the first run creates a root commit containing only the two dated readings', async () => {
  const {writes, fetcher} = fixture();
  const {snapshot} = await publishSnapshot('test-only', fetcher);
  assert.deepEqual(Object.keys(snapshot), ['github_contributors', 'volunteer_pledges']);
  for (const [name, value] of Object.entries(snapshot)) {
    assert.deepEqual(Object.keys(value), ['count', 'as_of']);
    assert.equal(value.count, name === 'github_contributors' ? 1 : 0);
    assert.equal(new Date(value.as_of).toISOString(), value.as_of);
  }
  const tree = writes[0].body;
  assert.equal(tree.base_tree, undefined);
  assert.deepEqual(tree.tree, [{path:'snapshot.json', mode:'100644', type:'blob',
    content:JSON.stringify(snapshot, null, 2) + '\n'}]);
  assert.deepEqual(writes[1].body.parents, []);
  assert.deepEqual(writes[2], {path:'git/refs', method:'POST',
    body:{ref:'refs/heads/community-activity', sha:'new-commit'}});
});

test('subsequent measurements preserve the existing tree and advance only by fast-forward', async () => {
  const {writes, fetcher} = fixture({parent:true});
  await publishSnapshot('test-only', fetcher);
  assert.equal(writes[0].body.base_tree, 'prior-tree');
  assert.deepEqual(writes[1].body.parents, ['parent']);
  assert.deepEqual(writes[2], {path:'git/refs/heads/community-activity', method:'PATCH',
    body:{sha:'new-commit', force:false}});
});

test('a changed issue identity produces no writes, and a competing update is never forced', async () => {
  const invalid = fixture({parent:true, issueId:11});
  await assert.rejects(() => publishSnapshot('test-only', invalid.fetcher));
  assert.equal(invalid.writes.length, 0);
  const raced = fixture({parent:true, conflict:true});
  await assert.rejects(() => publishSnapshot('test-only', raced.fetcher), /422/);
  assert.equal(raced.writes.length, 3);
  assert.equal(raced.writes[2].body.force, false);
});
