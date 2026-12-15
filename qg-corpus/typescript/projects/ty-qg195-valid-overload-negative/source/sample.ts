export {};
function overloaded(value: number): number;
function overloaded(value: string): string;
function overloaded(value: number | string): number | string { return value; }
