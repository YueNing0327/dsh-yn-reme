export class TypertRemoteService {
  constructor(ctx, name) {
    this.ctx = ctx;
    this.name = name;
  }
}
export function Remote(name) {
  return (value) => value;
}
