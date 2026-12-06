const ViewKettleDesk = {
  props: ["canWrite"],
  data() {
    return {
      boards: [],
      loading: false,
      err: "",
      msg: "",
      form: { kettle_code: "K-03", channel: "甲路耳机", race_id: "CF13-DEMO", minutes: 45 },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      this.loading = true;
      try {
        const d = await CorkApi.json("/api/kettle-board");
        this.boards = d.items || [];
        if (!this.boards.some((b) => b.kettle_code === this.form.kettle_code) && this.boards.length) {
          this.form.kettle_code = this.boards[0].kettle_code;
        }
        this.err = "";
      } catch (e) {
        this.err = e.message;
      } finally {
        this.loading = false;
      }
    },
    current() {
      return this.boards.find((b) => b.kettle_code === this.form.kettle_code) || null;
    },
    rowClass(o) {
      // 涂色口径与后端 paint_class 一致；败方行必须涂成已占（争用败）。
      if (o.state === "正式") return "kettle-row--winner-formal";
      if (o.state === "作废") return "kettle-row--loser-occupied";
      return "kettle-row--intent";
    },
    badgeClass(o) {
      if (o.state === "正式") return "badge kettle-badge-winner";
      if (o.state === "作废") return "badge kettle-badge-loser";
      return "badge";
    },
    mirageAny(b) {
      return b && b.mirage && (b.mirage.double_occupation_mirage ||
        b.mirage.timer_start_mirage || b.mirage.valve_occupied_mirage);
    },
    async grabAndIntent() {
      if (!this.canWrite) return;
      try {
        const g = await CorkApi.kettleGrab(this.form.kettle_code, {
          channel: this.form.channel, race_id: this.form.race_id, note: "占用页两路抢占",
        });
        await CorkApi.kettleIntent(this.form.kettle_code, {
          channel: this.form.channel, race_id: this.form.race_id,
          lock_token: g.item.lock_token, note: "并行意向",
        });
        this.msg = `已为「${this.form.channel}」登记占锁凭证并写入并行意向（占锁双成功，不否决另一路）`;
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async confirm(token) {
      if (!this.canWrite) return;
      try {
        const r = await CorkApi.kettleConfirm(this.form.kettle_code, token);
        this.msg = `胜方确认：正式占用戳 ${r.item.token} 落下唯一一记，败方意向作废并留争用痕`;
        await this.load();
      } catch (e) {
        this.err = e.message;
        await this.load();
      }
    },
    async startTimer() {
      if (!this.canWrite) return;
      try {
        await CorkApi.kettleTimerStart(this.form.kettle_code, { minutes: this.form.minutes });
        this.msg = "计时已开（仅认胜方唯一正式占用戳）";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>釜占用 · 双路抢蒸煮釜占用</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem;line-height:1.6">
        corkfloat-13 裁决口径（草案派，只保留一种）：两路先写<b>并行意向</b>并各自取得占锁凭证
        （占锁双成功，釜占锁只管抢占）；胜方点确认时落下<b>唯一一记正式占用戳</b>，
        败方意向作废、记录保留并留下<b>争用痕</b>，蒸煮页把败方涂成已占。
        同釜两枚正式占用同时存在即判失败。
      </p>
      <div class="form-row"><label>釜号</label>
        <select v-model="form.kettle_code" @change="load" :disabled="!canWrite">
          <option v-for="b in boards" :key="b.kettle_code" :value="b.kettle_code">{{b.name}}（{{b.kettle_code}}）</option>
        </select>
      </div>
      <div class="form-row"><label>通道（耳机路）</label><input v-model="form.channel" :disabled="!canWrite" placeholder="甲路耳机 / 乙路耳机" /></div>
      <div class="form-row"><label>争用批次号 race_id</label><input v-model="form.race_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>计时分钟（胜方落戳后可开）</label><input type="number" v-model.number="form.minutes" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="grabAndIntent">本路占锁 + 写并行意向</button>
      <button class="btn ghost" :disabled="!canWrite" @click="startTimer">开蒸煮计时</button>
      <button class="btn ghost" @click="load">刷新看板</button>
    </div>

    <div v-for="b in boards" :key="b.kettle_code" class="panel kettle-board" :class="{'kettle-board--mirage': mirageAny(b)}">
      <h2>{{b.name}} <span class="kettle-code">{{b.kettle_code}}</span>
        <span class="badge">{{b.status}}</span>
        <span v-if="b.formal" class="badge kettle-badge-winner">正式占用：{{b.formal.channel}}</span>
        <span v-else class="badge kettle-badge-idle">无正式戳</span>
        <span v-if="mirageAny(b)" class="err kettle-mirage-flag">假象报红</span>
      </h2>
      <p style="font-size:.82rem;color:#5a6b60;margin-bottom:.5rem">
        计时：<b>{{b.timer.state}}</b><span v-if="b.timer.timer_start_mirage" class="err">（计时可开假象）</span>
        ｜ 阀位：<b>{{b.valve.position_text}}</b>
        <span v-if="b.valve.occupied">· 已占（{{b.valve.occupant_channel}}）</span>
        <span v-if="b.valve.valve_occupied_mirage" class="err">（阀位已占假象）</span>
        ｜ 双占假象：<span :class="b.mirage.double_occupation_mirage ? 'err' : ''">{{b.mirage.double_occupation_mirage ? '双正式共存判失败' : '正常'}}</span>
      </p>
      <table class="data kettle-occ-table">
        <thead><tr><th>占用令牌</th><th>通道</th><th>序号</th><th>裁决状态</th><th>占锁凭证</th><th>时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="o in b.occupations" :key="o.token" :class="rowClass(o)">
            <td class="kettle-token">{{o.token}}</td>
            <td>{{o.channel}}</td>
            <td>#{{o.token_seq}}</td>
            <td><span :class="badgeClass(o)">{{o.paint_label || (o.state === '正式' ? '正式占用' : o.state === '作废' ? '已占·争用败' : '并行意向')}}</span></td>
            <td class="kettle-token">{{o.lock_token || '—'}}</td>
            <td>{{o.confirmed_at || o.voided_at || o.created_at}}</td>
            <td>
              <button v-if="o.state==='意向' && canWrite" class="btn ghost" @click="confirm(o.token)">胜方确认落戳</button>
              <span v-else-if="o.state==='正式'" class="badge">唯一正式占用戳</span>
              <span v-else class="kettle-loser-note">败方作废·留争用痕</span>
            </td>
          </tr>
          <tr v-if="!b.occupations.length"><td colspan="7" style="color:#8a978d">尚无占用记录</td></tr>
        </tbody>
      </table>

      <h3 style="font-size:.92rem;color:#1f6b5c;margin:.8rem 0 .4rem">争用痕（kettle_contention_traces）</h3>
      <table class="data">
        <thead><tr><th>race</th><th>胜方令牌</th><th>败方令牌</th><th>胜方通道</th><th>败方通道</th><th>时间</th></tr></thead>
        <tbody>
          <tr v-for="t in b.contentions" :key="t.id" class="kettle-row--loser-occupied">
            <td>{{t.race_id}}</td><td class="kettle-token">{{t.winner_token}}</td><td class="kettle-token">{{t.loser_token}}</td>
            <td>{{t.winner_channel}}</td><td>{{t.loser_channel}}</td><td>{{t.created_at}}</td>
          </tr>
          <tr v-if="!b.contentions.length"><td colspan="6" style="color:#8a978d">暂无争用痕</td></tr>
        </tbody>
      </table>

      <details style="margin-top:.6rem">
        <summary style="cursor:pointer;font-size:.84rem;color:#4a5c52">锁层抢占凭证（flow_lock_grabs）</summary>
        <table class="data" style="margin-top:.4rem">
          <thead><tr><th>lock_key</th><th>通道</th><th>lock_token</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="g in b.grabs" :key="g.id"><td>{{g.lock_key}}</td><td>{{g.channel}}</td><td class="kettle-token">{{g.lock_token}}</td><td>{{g.grabbed_at}}</td></tr>
            <tr v-if="!b.grabs.length"><td colspan="4" style="color:#8a978d">暂无抢占登记</td></tr>
          </tbody>
        </table>
      </details>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
