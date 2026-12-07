// Publish the two verified public readings using this repository's Actions token.
import {pathToFileURL} from 'node:url';
import {githubCount, volunteerCount} from './community.mjs';

const repository = 'finn-ship-it/ramweave';
const api = 'https://api.github.com/repos/' + repository;
const branch = 'community-activity';

export async function publishSnapshot(token, fetcher = fetch) {
  if (!token) throw new Error('The repository Actions token is required.');
  async function authenticated(url, options = {}) {
    if (!String(url).startsWith(api + '/')) throw new Error('Unexpected GitHub API destination.');
    const headers = new Headers(options.headers);
    headers.set('Authorization', 'Bearer ' + token);
    headers.set('Accept', 'application/vnd.github+json');
    headers.set('User-Agent', 'RamWeave-community-activity');
    if (options.body) headers.set('Content-Type', 'application/json');
    return fetcher(url, {...options, headers, redirect:'manual', signal:options.signal ?? AbortSignal.timeout(15000)});
  }

  async function git(path, method = 'GET', body, allowMissing = false) {
    const response = await authenticated(api + '/git/' + path, {method, body:body && JSON.stringify(body)});
    if (allowMissing && response.status === 404) return null;
    if (!response.ok) throw new Error('GitHub ' + method + ' ' + path + ' returned ' + response.status);
    return response.json();
  }

  async function reading(measure) {
    const count = await measure(authenticated);
    return {count, as_of:new Date().toISOString()};
  }

  const ref = await git('ref/heads/' + branch, 'GET', undefined, true);
  const parent = ref ? await git('commits/' + ref.object.sha) : null;
  const [contributors, pledges] = await Promise.all([reading(githubCount), reading(volunteerCount)]);
  const snapshot = {github_contributors:contributors, volunteer_pledges:pledges};
  const entry = {path:'snapshot.json', mode:'100644', type:'blob', content:JSON.stringify(snapshot, null, 2) + '\n'};
  const tree = await git('trees', 'POST', {base_tree:parent?.tree.sha, tree:[entry]});
  const commit = await git('commits', 'POST', {
    message:'Record verified public community counts', tree:tree.sha, parents:parent ? [parent.sha] : []
  });
  if (parent) {
    await git('refs/heads/' + branch, 'PATCH', {sha:commit.sha, force:false});
  } else {
    await git('refs', 'POST', {ref:'refs/heads/' + branch, sha:commit.sha});
  }
  return {commit:commit.sha, snapshot};
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (process.env.GITHUB_ACTIONS !== 'true' || process.env.GITHUB_REPOSITORY !== repository ||
      process.env.GITHUB_REF !== 'refs/heads/main') {
    throw new Error('Run this publisher from the official repository’s main-branch workflow.');
  }
  const {commit, snapshot} = await publishSnapshot(process.env.GITHUB_TOKEN);
  console.log('Published snapshot.json in ' + commit);
  for (const [name, value] of Object.entries(snapshot)) console.log(name, value.count, value.as_of);
}
