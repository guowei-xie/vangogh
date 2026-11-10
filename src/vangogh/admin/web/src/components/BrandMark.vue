<template>
  <span class="brand-mark" aria-hidden="true">
    <i></i>
    <i></i>
    <i></i>
  </span>
</template>

<style scoped>
/* 品牌标识：三环交错旋转，登录页 .ring 光环的缩小版（配色改为常态显色）。
   缩到 26px 后登录页那套「同心 blob 互相偏移」会糊成一个圈——1px 级的形变看不出来，
   所以三环改用同一个形变更夸张的 blob，靠 120° 起始相位错开 + 三种转速（6s/4s/10s 反转）
   保证任意时刻都是三条可辨的交错弧线，而不是一条彩色粗边。 */
.brand-mark {
  position: relative;
  flex-shrink: 0;
  width: var(--brand-mark-size, 26px);
  height: var(--brand-mark-size, 26px);
}

.brand-mark i {
  position: absolute;
  inset: 0;
  border: 2px solid currentColor;
  border-radius: 30% 70% 70% 30% / 30% 30% 70% 70%;
  transition: border-width 0.3s, filter 0.3s;
}

/* 负 animation-delay = 起始相位：-(deg/360)*duration */
.brand-mark i:nth-child(1) {
  color: var(--ht-mark-1);
  animation: ringSpin 6s linear infinite;
}

.brand-mark i:nth-child(2) {
  color: var(--ht-mark-2);
  animation: ringSpin 4s linear infinite -1.333s;
}

.brand-mark i:nth-child(3) {
  color: var(--ht-mark-3);
  animation: ringSpin 10s linear infinite reverse;
  animation-delay: -3.333s;
}

@keyframes ringSpin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  /* 动画停掉后三环会全部回到 0° 重叠成一个圈，所以静态相位要显式写死 */
  .brand-mark i {
    animation: none;
  }
  .brand-mark i:nth-child(2) {
    rotate: 120deg;
  }
  .brand-mark i:nth-child(3) {
    rotate: 240deg;
  }
}
</style>
