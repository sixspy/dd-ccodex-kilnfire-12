import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;
export function createLoadingDesk() {
  return defineComponent({
    name: "LoadingDesk",
    setup() {
      const items = ref([]);
      const currentGlaze = ref(null);
      const form = ref({ cart_id: 1, firing_id: null, glaze_batch_id: null, sagger_code: "SG-方12", tier: 1, piece_count: 4 });
      const density = ref(null);
      const msg = ref("");
      async function loadCurrent() {
        try {
          currentGlaze.value = await api("/api/glazes/current");
          form.value.glaze_batch_id = currentGlaze.value.id;
        } catch (e) {
          currentGlaze.value = null;
          form.value.glaze_batch_id = null;
        }
      }
      async function load() {
        items.value = (await api("/api/loading")).items || [];
        await loadCurrent();
      }
      async function add() {
        msg.value = "";
        try {
          await api("/api/loading", { method: "POST", body: form.value });
          density.value = await api(`/api/loading/density/${form.value.cart_id}`);
          await load();
        } catch (e) { msg.value = e.message; }
      }
      onMounted(load);
      return { items, currentGlaze, form, density, msg, add, load };
    },
    template: `
    <div class="panel">
      <h3>装窑明细（正式装窑）</h3>
      <p class="muted">现行釉批以服务端名册为准，旧批号提交将被整笔拒绝：
        <span class="tag-ok" v-if="currentGlaze">{{ currentGlaze.batch_no }}（ID {{ currentGlaze.id }} / 换批序号 {{ currentGlaze.activated_seq }}）</span>
        <span class="tag-bad" v-else>暂无现行釉批</span>
      </p>
      <div class="row">
        <div><label>窑车ID</label><input type="number" v-model.number="form.cart_id" /></div>
        <div><label>釉料批次ID</label><input type="number" v-model.number="form.glaze_batch_id" /></div>
        <div><label>匣钵</label><input v-model="form.sagger_code" /></div>
        <div><label>层位</label><input type="number" v-model.number="form.tier" /></div>
        <div><label>件数</label><input type="number" v-model.number="form.piece_count" /></div>
        <div><label>&nbsp;</label><button class="primary" @click="add">登记</button></div>
      </div>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
      <p class="muted" v-if="density">密度：{{ density.piece_count }} 件 / {{ density.avg_per_tier }} 件每层</p>
    </div>
    <div class="panel">
      <table>
        <thead><tr><th>ID</th><th>车</th><th>釉批ID</th><th>换批序号</th><th>匣钵</th><th>层</th><th>件</th></tr></thead>
        <tbody>
          <tr v-for="it in items" :key="it.id">
            <td>{{ it.id }}</td><td>{{ it.cart_id }}</td>
            <td>{{ it.glaze_batch_id }}</td><td>{{ it.glaze_swap_seq }}</td>
            <td>{{ it.sagger_code }}</td><td>{{ it.tier }}</td><td>{{ it.piece_count }}</td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
