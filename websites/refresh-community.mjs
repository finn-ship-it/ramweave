// Maintainer command. Read public GitHub aggregates and update the offline release readings.
import {rename, writeFile} from 'node:fs/promises';
import {githubCount, volunteerCount} from './community.mjs';
import previous from './community-readings.mjs';

const file = new URL('./community-readings.mjs', import.meta.url);
const next = {...previous};
const fields = Object.entries({github_contributors:githubCount, volunteer_pledges:volunteerCount});
const checked = await Promise.allSettled(fields.map(async ([,getCount]) => {
  const count = await getCount();
  return {count, as_of:new Date().toISOString()};
}));
let successes = 0;
for (const [index, [name]] of fields.entries()) {
  if (checked[index].status === 'fulfilled') {
    next[name] = checked[index].value;
    successes++;
    console.log(name, next[name].count, next[name].as_of);
  } else {
    console.error(name, checked[index].reason?.reason || 'unavailable');
  }
}
if (successes) {
  const tmp = new URL('./.community-readings-' + process.pid + '.tmp', file);
  const content = '// Verified directly against the public GitHub repository and participation issue.\n' +
    'export default ' + JSON.stringify(next, null, 2) + ';\n';
  await writeFile(tmp, content, {flag:'wx'});
  await rename(tmp, file);
}
if (successes !== fields.length) process.exitCode = 1;
