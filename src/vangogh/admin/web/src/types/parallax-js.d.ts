declare module 'parallax-js' {
  // 只声明本项目实际用到的最小 API 面。
  export default class Parallax {
    constructor(el: HTMLElement)
    destroy(): void
  }
}
