import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;
export function createGlazeBatch() {
  return defineComponent({
    name: "GlazeBatch",
    setup() {
      const items = ref([]);
      const current = ref(null);
      const form = ref({ batch_no: "", formula: "", note: "" });
      async function load() {
        items.value = (await api("/api/glazes")).items || [];
        try { current.value = await api("/api/glazes/current"); }
        catch (e) { current.value = null; }
      }
      async function create() { await api("/api/glazes", { method: "POST", body: form.value }); await load(); }
      async function activate(id) { await api(`/api/glazes/${id}/activate`, { method: "POST", body: {} }); await load(); }
      async function close(id) { await api(`/api/glazes/${id}/close`, { method: "POST", body: {} }); await load(); }
      onMounted(load);
      return { items, current, form, create, activate, close };
    },
    template: `
    <div class="panel">
      <h3>釉料批次</h3>
      <p class="muted">现行釉批（换批确认后旧批即禁续装正式装窑行）：
        <span class="tag-ok" v-if="current">{{ current.batch_no }}（序号 {{ current.activated_seq }}）</span>
        <span class="tag-bad" v-else>暂无现行批</span>
      </p>
      <div class="row">
        <div><label>批号</label><input v-model="form.batch_no" /></div>
        <div><label>配方</label><input v-model="form.formula" /></div>
        <div><label>备注</label><input v-model="form.note" /></div>
        <div><label>&nbsp;</label><button class="primary" @click="create">新建</button></div>
      </div>
    </div>
    <div class="panel">
      <table>
        <thead><tr><th>ID</th><th>批号</th><th>配方</th><th>状态</th><th>现行</th><th></th></tr></thead>
        <tbody>
          <tr v-for="it in items" :key="it.id">
            <td>{{ it.id }}</td><td>{{ it.batch_no }}</td><td>{{ it.formula }}</td><td>{{ it.status }}</td>
            <td>
              <span class="tag-ok" v-if="it.is_current">现行可装</span>
              <span class="tag-bad" v-else>旧批禁装</span>
            </td>
            <td>
              <button class="ghost" v-if="!it.is_current" @click="activate(it.id)">换批确认</button>
              <button class="ghost" v-if="it.status==='open' && !it.is_current" @click="close(it.id)">关闭</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
