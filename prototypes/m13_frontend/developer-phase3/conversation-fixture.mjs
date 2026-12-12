// Synthetic review narrative. Every token is rendered as text or escaped markup.
export function inspectionMarkdown(session) {
  return [
    '## Inspection',
    'I inspected **'+session.file+'** using `$'+session.skill+'`. The supplied image is a synthetic launch preview.',
    '- Checked the request boundary before comparing values.',
    '- Traced the return value through the caller without editing the snapshot.',
    '- Confirmed the proposed repair is limited to the selected file.',
    '## Verification plan',
    'The script below illustrates the **fixture check** shown in the execution drawer.',
    '```text',
    'read approved synthetic snapshot',
    'compare current and expected fixture values',
    'record exit code and exact source evidence',
    '```',
    'The result is tied to `'+session.commit+'`. Approval is required before the simulated verifier starts.',
  ].join('\n');
}

export function renderFixtureMarkdown(source, escape) {
  const inline = line => line.split(/(`[^`]+`|\*\*[^*]+\*\*)/).map(token => {
    if (token.startsWith('`') && token.endsWith('`') && token.length > 1) return '<code>'+escape(token.slice(1,-1))+'</code>';
    if (token.startsWith('**') && token.endsWith('**') && token.length > 3) return '<strong>'+escape(token.slice(2,-2))+'</strong>';
    return escape(token);
  }).join('');
  const blocks = [];
  let code = null;
  let list = [];
  const flush = () => {
    if (list.length) blocks.push('<ul>'+list.map(row=>'<li>'+inline(row)+'</li>').join('')+'</ul>');
    list = [];
  };
  for (const line of source.split('\n')) {
    if (line.startsWith('```')) {
      flush();
      if (code === null) code = [];
      else { blocks.push('<pre>'+escape(code.join('\n'))+'</pre>'); code = null; }
    } else if (code !== null) code.push(line);
    else if (line.startsWith('- ')) list.push(line.slice(2));
    else {
      flush();
      if (line.startsWith('## ')) blocks.push('<h2>'+inline(line.slice(3))+'</h2>');
      else if (line) blocks.push('<p>'+inline(line)+'</p>');
    }
  }
  flush();
  if (code !== null) blocks.push('<pre>'+escape(code.join('\n'))+'</pre>');
  return blocks.join('');
}
