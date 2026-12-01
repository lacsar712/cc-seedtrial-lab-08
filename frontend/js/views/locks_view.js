export const locksView = `
<section class="view" v-if="tab===6">
  <header class="view-head"><h2>争用锁</h2><p class="muted">发证互斥占位</p></header>
  <div class="toolbar" v-if="canDispatch">
    <input v-model="lockKey" placeholder="锁键 草案升正互斥:季:品种" />
    <button class="btn accent" @click="acquireLock">获取</button>
    <button class="btn" @click="releaseLock">释放</button>
  </div>
  <p class="hint">升正草案须先持「草案升正互斥」锁；争用败方只留争用痕，不得写入正式证册。</p>
  <table class="data-table">
    <thead><tr><th>键</th><th>持有人</th><th>获取时刻</th><th>TTL</th></tr></thead>
    <tbody>
      <tr v-for="l in locks" :key="l.lock_key">
        <td>{{ l.lock_key }}</td><td>{{ l.holder }}</td><td>{{ l.acquired_at }}</td><td class="num">{{ l.ttl_seconds }}</td>
      </tr>
    </tbody>
  </table>
</section>`;
