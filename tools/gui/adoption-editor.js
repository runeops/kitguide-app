/* Shared native-adoption controls for browser and Windows. No install policy. */
(() => {
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  class AdoptionEditor extends HTMLElement {
    set transport(value) { this.call = value; this.refresh(); }
    async refresh() { if (this.call) await this.perform(async () => { this.data = await this.call('discover-existing', {}); this.render(); }); }
    async perform(action) {
      if (this.busy) return;
      this.busy = true;
      try { await action(); }
      catch (error) { const node = this.querySelector('[role=status]'); if(node) node.textContent = String(error.message || error); }
      finally { this.busy = false; this.querySelectorAll('button').forEach(b => b.disabled = false); }
    }
    render() {
      const groups = this.data?.groups || [];
      this.innerHTML = `<p>Keep your existing addon files and settings. Select packages and their GitHub or CurseForge update source.</p>
        <div class="actions library-actions"><button data-all>Select all matched</button><button data-none>Clear selection</button><button data-refresh>Refresh folders</button></div>
        ${groups.map((g,i) => {
          const main = g.modules[0], source = main.linked_source || main.preferred || '';
          const protectedGroup = g.modules.some(row => row.status === 'protected');
          return `<article class="panel library-release" data-group="${i}"><label><input type="checkbox" data-pick ${protectedGroup ? 'disabled' : ''}> <strong>${escape(g.name)}</strong> · ${g.modules.length} folder${g.modules.length===1?'':'s'}</label>
          <details><summary>Modules and dependencies</summary>${g.modules.map(m=>`<p><strong>${escape(m.name)}</strong> <small>${escape(m.folder)}</small><br>${(m.required||[]).map(d=>`Required: ${escape(d.folder)}${d.present?'':' (missing)'}`).join(' · ')} ${(m.optional||[]).length ? `Optional: ${escape(m.optional.map(d=>d.folder).join(', '))}` : ''}</p>`).join('')}</details>
          ${protectedGroup ? '<p>Protected local project — left intact.</p>' : `<label>Update publisher<input type="url" data-source aria-label="Publisher for ${escape(g.name)}" value="${escape(source)}" placeholder="Paste a GitHub or CurseForge addon link"></label><small>${escape(g.evidence)}${main.curseforge_id ? ` · CurseForge project ${main.curseforge_id}` : ''}</small>`}</article>`;
        }).join('') || '<p>No unmanaged addon folders remain.</p>'}
        <p role="status" aria-live="polite"></p><button class="primary button gold" data-manage>Manage selected addons</button>
        <p class="subtle">Add-on files are kept. Use Kitguide for future updates to this installation; other managers are not reconfigured.</p>`;
      this.querySelector('[data-all]').onclick = () => this.querySelectorAll('[data-group]').forEach(row => { const pick=row.querySelector('[data-pick]'); pick.checked = !pick.disabled && !!row.querySelector('[data-source]')?.value.trim(); });
      this.querySelector('[data-none]').onclick = () => this.querySelectorAll('[data-pick]').forEach(p=>p.checked=false);
      this.querySelector('[data-refresh]').onclick = () => this.refresh();
      this.querySelector('[data-manage]').onclick = () => this.perform(async () => {
        const selections = [...this.querySelectorAll('[data-group]')].filter(row=>row.querySelector('[data-pick]').checked).map(row=>({folder:groups[Number(row.dataset.group)].modules[0].folder,source:row.querySelector('[data-source]').value.trim()}));
        this.querySelector('[role=status]').textContent = `Identifying ${selections.length} selected packages…`;
        this.querySelectorAll('button').forEach(b=>b.disabled=true);
        const plan=await this.call('adoption-preview',{selections});
        const result=await this.call('apply',{plan:plan.id});
        this.data=await this.call('discover-existing',{}); this.render();
        this.querySelector('[role=status]').textContent=result.message;
        this.dispatchEvent(new CustomEvent('adopted',{bubbles:true,detail:result}));
      });
    }
    connectedCallback() { this.innerHTML='<p role="status">Reading existing addon folders…</p>'; }
  }
  if(!customElements.get('addon-adoption-editor')) customElements.define('addon-adoption-editor',AdoptionEditor);
})();
