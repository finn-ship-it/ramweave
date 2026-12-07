// The page remains readable when JavaScript or the public source is unavailable.
async function showCommunityCounts() {
  const response = await fetch('/api/community', {credentials:'omit', redirect:'error'});
  if (!response.ok) return;
  const data = await response.json();
  const dateFormat = new Intl.DateTimeFormat('en-GB', {dateStyle:'medium',timeStyle:'short',timeZone:'UTC'});
  const fields = [
    ['github_contributors', '[data-community-count]', '[data-contributors-as-of]'],
    ['volunteer_pledges', '[data-public-pledges]', '[data-pledges-as-of]']
  ];
  for (const [name, countElement, dateElement] of fields) {
    const count = data[name];
    if (!Number.isSafeInteger(count) || count < 0) continue;
    document.querySelector(countElement).textContent = count.toLocaleString('en-GB');
    const observation = data.observations?.[name];
    const date = observation?.as_of || data.as_of;
    if (typeof date !== 'string' || !Number.isFinite(Date.parse(date))) continue;
    const checked = dateFormat.format(new Date(date)) + ' UTC';
    const lastVerified = observation?.source === 'last_verified';
    document.querySelector(dateElement).textContent = lastVerified
      ? 'Last verified ' + checked + ' · refresh unavailable'
      : 'GitHub checked ' + checked;
  }
}

showCommunityCounts().catch(() => {});
