const ViewValveDesk = {
  props: ["canWrite"],
  data() {
    return {
      boards: [],
      err: "",
      msg: "",
      form: { kettle_code: "K-03" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const d = await CorkApi.json("/api/kettle-board");
        this.boards = d.items || [];
        if (!this.boards.some((b) => b.kettle_code === this.form.kettle_code) && this.boards.length) {
          this.form.kettle_code = this.boards[0].kettle_code;
        }
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    current() {
      return this.boards.find((b) => b.kettle_code === this.form.kettle_code) || null;
    },
    async setPosition(position) {
      if (!this.canWrite) return;
      try {
        await CorkApi.json(`/api/kettles/${encodeURIComponent(this.form.kettle_code)}/valve/position`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ position }),
        });
        this.msg = `阀位已切到「${position}」（物理阀位，不改变占用归属）`;
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async claim() {
      if (!this.canWrite) return;
      const b = this.current();
      const token = b && b.formal ? b.formal.token : "";
      if (!token) {
        this.err = "该釜尚无胜方唯一正式占用戳，不能认领阀位（阀位已占假象拦截）";
        return;
      }
      try {
        const r = await CorkApi.json(`/api/kettles/${encodeURIComponent(this.form.kettle_code)}/valve/claim`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token }),
        });
        this.msg = `阀位已由胜方「${r.data.occupant_channel}」认领`;
        await this.load();
      } catch (e) {
        this.err = e.message;
        await this.load();
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>阀位服务 · 蒸煮釜进汽阀</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem;line-height:1.6">
        阀位是否「已占」只认该釜<b>唯一正式占用戳</b>的胜方通道；并行意向、占锁凭证、
        败方作废令牌都不得把阀位涂成已占。凭证漂移到败方/缺失令牌时亮
        <b>阀位已占假象（valve_occupied_mirage）</b>红标，occupied 仍按正式台账如实推导。
      </p>
      <div class="form-row"><label>釜号</label>
        <select v-model="form.kettle_code" @change="load">
          <option v-for="b in boards" :key="b.kettle_code" :value="b.kettle_code">{{b.name}}（{{b.kettle_code}}）</option>
        </select>
      </div>
      <button class="btn" :disabled="!canWrite" @click="setPosition('开')">阀开·进汽</button>
      <button class="btn ghost" :disabled="!canWrite" @click="setPosition('关')">阀关·断汽</button>
      <button class="btn ghost" :disabled="!canWrite" @click="claim">胜方正式戳认领阀位</button>
      <button class="btn ghost" @click="load">刷新</button>
    </div>

    <div v-for="b in boards" :key="b.kettle_code" class="panel" :class="{'kettle-board--mirage': b.valve.valve_occupied_mirage}">
      <h2>{{b.name}} <span class="kettle-code">{{b.kettle_code}}</span></h2>
      <table class="data">
        <thead><tr><th>物理阀位</th><th>占用归属</th><th>认领凭证</th><th>假象检测</th><th>更新</th></tr></thead>
        <tbody>
          <tr :class="b.valve.valve_occupied_mirage ? 'kettle-row--loser-occupied' : ''">
            <td>
              <span class="badge" :class="b.valve.position==='开' ? 'kettle-badge-winner' : ''">{{b.valve.position_text}}</span>
            </td>
            <td>
              <span v-if="b.valve.occupied" class="badge kettle-badge-winner">阀位已占 · {{b.valve.occupant_channel}}</span>
              <span v-else class="badge kettle-badge-idle">阀位未占（无唯一正式戳）</span>
            </td>
            <td class="kettle-token">{{b.valve.claimed_token || '—'}}</td>
            <td>
              <span v-if="b.valve.valve_occupied_mirage" class="err">阀位已占假象：{{b.valve.mirage_reason}}</span>
              <span v-else style="color:#1f6b5c">正常（valve_occupied_mirage=false）</span>
            </td>
            <td>{{b.valve.updated_at || '—'}} {{b.valve.updated_by}}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
