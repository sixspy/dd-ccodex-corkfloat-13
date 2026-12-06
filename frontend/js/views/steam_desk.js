const ViewSteamDesk = {
  props: ["canWrite"],
  data() {
    return {
      steam: [],
      boards: [],
      err: "",
      msg: "",
      st: { batch_code: "", blank_id: null, pick_id: null, minutes: 45, temp_c: 102 },
    };
  },
  async mounted() {
    await this.load();
    await this.loadKettles();
  },
  methods: {
    async load() {
      try {
        const st = await CorkApi.json("/api/steam/batches");
        this.steam = st.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async loadKettles() {
      try {
        const d = await CorkApi.json("/api/kettle-board");
        this.boards = d.items || [];
      } catch (e) {
        this.err = e.message;
      }
    },
    kettleRowClass(o) {
      // 蒸煮页把败方涂成已占：败方作废行使用 loser-occupied 涂色。
      if (o.state === "正式") return "kettle-row--winner-formal";
      if (o.state === "作废") return "kettle-row--loser-occupied";
      return "kettle-row--intent";
    },
    async openSteam() {
      if (!this.canWrite) return;
      try {
        await CorkApi.steamOpen(this.st);
        this.msg = "蒸煮消毒已开";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async closeSteam(id) {
      if (!this.canWrite) return;
      try {
        await CorkApi.steamClose(id);
        this.msg = "消毒已结批";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel kettle-steam-panel">
      <h2>蒸煮釜占用 · 三号釜双路争用</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem;line-height:1.6">
        跨班交接两路同时喊占三号釜时，本页按草案派裁决渲染：胜方唯一正式占用戳标绿；
        <b>败方记录保留并涂成已占</b>（<code>kettle-row--loser-occupied</code>，文案「已占·争用败」），
        争用痕可在「釜占用」页查看。两枚正式占用共存即判失败。
      </p>
      <div v-for="b in boards" :key="b.kettle_code" class="kettle-board-mini">
        <h3 style="font-size:.95rem;color:#1f6b5c;margin:.4rem 0">
          {{b.name}}（{{b.kettle_code}}）
          <span class="badge">{{b.status}}</span>
          <span v-if="b.formal" class="badge kettle-badge-winner">正式占用 · {{b.formal.channel}}</span>
          <span v-else class="badge kettle-badge-idle">无正式戳</span>
          <span v-if="b.mirage.double_occupation_mirage" class="err">双占假象</span>
        </h3>
        <table class="data kettle-occ-table">
          <thead><tr><th>通道</th><th>令牌</th><th>裁决</th><th>涂色口径</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="o in b.occupations" :key="o.token" :class="kettleRowClass(o)">
              <td>{{o.channel}}</td>
              <td class="kettle-token">{{o.token}}</td>
              <td>
                <span :class="o.state==='正式' ? 'badge kettle-badge-winner' : (o.state==='作废' ? 'badge kettle-badge-loser' : 'badge')">
                  {{o.paint_label || o.state}}
                </span>
              </td>
              <td>
                <span v-if="o.state==='作废'" class="kettle-loser-note">败方已涂成已占 · 争用痕保留</span>
                <span v-else-if="o.state==='正式'" class="kettle-winner-note">胜方唯一正式占用</span>
                <span v-else style="color:#5a6b60">并行意向待确认</span>
              </td>
              <td>{{o.confirmed_at || o.voided_at || o.created_at}}</td>
            </tr>
            <tr v-if="!b.occupations.length"><td colspan="5" style="color:#8a978d">本釜暂无占用记录</td></tr>
          </tbody>
        </table>
      </div>
      <button class="btn ghost" @click="loadKettles">刷新釜占用</button>
    </div>

    <div class="panel">
      <h2>蒸煮消毒批次</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">正式检选通过后开消毒；结批后方可入垛出库。蒸煮计时须以釜的唯一正式占用戳为前提。</p>
      <div class="form-row"><label>批次号</label><input v-model="st.batch_code" :disabled="!canWrite" /></div>
      <div class="form-row"><label>冲坯 id</label><input type="number" v-model.number="st.blank_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>检选 id</label><input type="number" v-model.number="st.pick_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>时长分钟</label><input type="number" v-model.number="st.minutes" :disabled="!canWrite" /></div>
      <div class="form-row"><label>槽温 ℃</label><input type="number" v-model.number="st.temp_c" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="openSteam">开消毒</button>
    </div>
    <div class="panel">
      <h2>消毒批次</h2>
      <table class="data">
        <thead><tr><th>批次</th><th>分钟</th><th>温度</th><th>结批</th><th></th></tr></thead>
        <tbody>
          <tr v-for="s in steam" :key="s.id">
            <td>{{s.batch_code}}</td><td>{{s.minutes}}</td><td>{{s.temp_c}}</td>
            <td>{{s.closed ? '是' : '否'}}</td>
            <td>
              <button v-if="!s.closed" class="btn ghost" :disabled="!canWrite" @click="closeSteam(s.id)">结批</button>
              <span v-else class="badge">已结</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
