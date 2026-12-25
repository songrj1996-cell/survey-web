// Exercise the actual platform sidebar while keeping workspace assertions in its content frame.
module.exports = function groupPlatformPage(host) {
  const embedded = host.frameLocator('#group-frame');
  let frame;
  async function visit(method, ...args) {
    // Questionnaire connectors are disabled in the offline group sandbox.
    await host.route('**/api/questionnaire-sources/capabilities',r=>r.fulfill({json:{}}),{times:1});
    await host.route('**/marked.min.js', r=>r.fulfill({contentType:'text/javascript',body:'window.marked={setOptions(){}};'}), {times:1});
    const result = await host[method](...args);
    const handle = await host.locator('#group-frame[src]').elementHandle();
    frame = await handle.contentFrame();
    await frame.waitForFunction(()=>typeof opsReady!=='undefined' && opsReady);
    return result;
  }
  async function nav(name) {
    await host.locator('[data-feature-group="groups"] .nav-item__header').filter({hasText:name}).click();
    const team = {'质量标注':'运营任务复核','奖励整理':'运营任务奖励'}[name];
    if (team) await host.getByRole('button',{name:team,exact:true}).click();
    await embedded.locator('#top h1').filter({hasText:name}).waitFor();
  }
  return new Proxy({host,nav,goto:(...args)=>visit('goto',...args),reload:(...args)=>visit('reload',...args)}, {
    get(target,key) {
      if(key in target)return target[key];
      if(key==='frameObject')return frame;
      const owner = typeof key==='string' && (key==='locator'||key.startsWith('getBy')) ? embedded
        : frame && typeof frame[key]==='function' && !['on','once','off','removeListener','waitForEvent'].includes(key) ? frame : host;
      return typeof owner[key]==='function'?owner[key].bind(owner):owner[key];
    }
  });
};
