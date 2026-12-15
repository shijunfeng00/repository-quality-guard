export {};

function shapeOne(value: number): number {
  const adjusted = value + 1;
  const result = adjusted * 2;
  return result;
}
function shapeTwo(value: number): number {
  const adjusted = value + 1;
  const result = adjusted * 2;
  return result;
}
function orphan(value: number): number { return value; }
function target(value: number): number { return value + 1; }
function wrapper(value: number): number { return target(value); }
