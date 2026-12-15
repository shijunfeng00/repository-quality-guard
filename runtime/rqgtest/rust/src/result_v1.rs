//! Portable result-v1 projection of an already executed Rust TestCase.
//! No serialization dependency, foreign runtime or shell command at test runtime.
use std::{fs, path::Path};
use crate::{Batch, Status};

#[derive(Debug)]
pub enum ResultError {
    InvalidContract(&'static str),
    SourceIo(std::io::Error),
}
impl std::fmt::Display for ResultError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self { Self::InvalidContract(m) => write!(f, "{m}"), Self::SourceIo(e) => write!(f, "{e}") }
    }
}
impl std::error::Error for ResultError {}

// SHA-256 according to FIPS 180-4, implemented here to keep the SDK dependency-free.
// Do not serialize unverified caller-provided hashes.
const K: [u32; 64] = [
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
];
fn sha256(bytes: &[u8]) -> [u8; 32] {
    let mut h: [u32; 8] = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    let bit_len = (bytes.len() as u64).wrapping_mul(8);
    let mut data = bytes.to_vec();
    data.push(0x80);
    while data.len() % 64 != 56 { data.push(0); }
    data.extend_from_slice(&bit_len.to_be_bytes());
    for chunk in data.chunks_exact(64) {
        let mut w = [0u32;64];
        for (i, s) in chunk.chunks_exact(4).enumerate().take(16) { w[i] = u32::from_be_bytes(s.try_into().unwrap()); }
        for i in 16..64 {
            let s0 = w[i-15].rotate_right(7) ^ w[i-15].rotate_right(18) ^ (w[i-15] >> 3);
            let s1 = w[i-2].rotate_right(17) ^ w[i-2].rotate_right(19) ^ (w[i-2] >> 10);
            w[i] = w[i-16].wrapping_add(s0).wrapping_add(w[i-7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut j] = h;
        for i in 0..64 {
            let x = j.wrapping_add(e.rotate_right(6)^e.rotate_right(11)^e.rotate_right(25))
                .wrapping_add((e&f)^(!e&g)).wrapping_add(K[i]).wrapping_add(w[i]);
            let y = (a.rotate_right(2)^a.rotate_right(13)^a.rotate_right(22))
                .wrapping_add((a&b)^(a&c)^(b&c));
            j=g; g=f; f=e; e=d.wrapping_add(x); d=c; c=b; b=a; a=x.wrapping_add(y);
        }
        for (dst, val) in h.iter_mut().zip([a,b,c,d,e,f,g,j]) { *dst = dst.wrapping_add(val); }
    }
    let mut output=[0u8;32];
    for (i,v) in h.iter().enumerate() { output[i*4..i*4+4].copy_from_slice(&v.to_be_bytes()); }
    output
}
fn json_str(v: &str) -> String {
    let mut s = String::from("\"");
    for c in v.chars() {
        match c {
            '"' => s.push_str("\\\""), '\\' => s.push_str("\\\\"), '\n' => s.push_str("\\n"),
            '\r' => s.push_str("\\r"), '\t' => s.push_str("\\t"),
            c if c <= '\u{001f}' => s.push_str(&format!("\\u{:04x}", c as u32)),
            _ => s.push(c),
        }
    }
    s.push('"'); s
}
fn hex_digest(bytes: &[u8]) -> String {
    sha256(bytes).iter().map(|b| format!("{b:02x}")).collect::<String>()
}

/// Validated, schema-compatible JSON report. `source_files` are physically read
/// for SHA-256 identity. No user-supplied digest can claim a nonexistent source.
/// `case_id` is the stable Case identity and `target` is the actual test target.
pub fn to_result_v1<P: AsRef<Path>>(
    batch: &Batch, case_id: &str, target: &str, source_files: &[P],
) -> Result<String, ResultError> {
    if case_id.trim().is_empty() || target.trim().is_empty() || source_files.is_empty() {
        return Err(ResultError::InvalidContract("Case ID, target and real source are required"));
    }
    let mut sources = std::collections::BTreeMap::new();
    for p in source_files {
        let p = p.as_ref();
        let key = p.to_str().ok_or(ResultError::InvalidContract("source path is not UTF-8"))?;
        if key.is_empty() || sources.contains_key(key) { return Err(ResultError::InvalidContract("source path empty or duplicated")); }
        let data = fs::read(p).map_err(ResultError::SourceIo)?;
        sources.insert(key.to_string(), hex_digest(&data));
    }
    let count = batch.samples.len();
    let passed = batch.samples.iter().filter(|s| s.status == Status::Pass).count();
    if count == 0 && batch.status != Status::Invalid { return Err(ResultError::InvalidContract("empty successful batch")); }
    if (batch.status == Status::Pass) != (count > 0 && passed == count && batch.invalid_reason.is_none()) {
        return Err(ResultError::InvalidContract("batch status/count mismatch"));
    }
    if batch.status == Status::Fail && passed == count { return Err(ResultError::InvalidContract("failure batch has no failed samples")); }
    let mut out=String::new();
    out.push_str("{\"protocol_version\":\"rqgtest/result/v1\",\"executor\":\"rqgtest/rust\",\"language\":\"rust\",");
    out.push_str(&format!("\"target\":{},",json_str(target)));
    out.push_str(&format!("\"environment\":{{\"runtime\":\"rust-native\",\"platform\":{},\"compiler\":{}}},",
        json_str(&format!("{}/{}",std::env::consts::OS,std::env::consts::ARCH)), json_str(env!("RQGTEST_RUSTC_VERSION"))));
    out.push_str(&format!("\"passed\":{passed},\"total\":{count},\"succeeded\":{},",batch.status==Status::Pass));
    out.push_str("\"invalid\":");
    match &batch.invalid_reason { Some(s) => out.push_str(&json_str(s)), None => out.push_str("null") }
    out.push_str(",\"samples\":[");
    for (i,s) in batch.samples.iter().enumerate() {
        if i>0 {out.push(',');}
        let status=match s.status { Status::Pass=>"PASS",Status::Fail=>"FAIL",Status::Invalid=>"INVALID" };
        out.push_str(&format!("{{\"name\":{},\"status\":{},\"detail\":{}}}",json_str(&format!("{case_id}[{}]", i+1)),json_str(status),json_str(&s.detail)));
    }
    out.push_str("],\"case_sha256\":{");
    for (i,(path,digest)) in sources.iter().enumerate() {
        if i>0 {out.push(',');}
        out.push_str(&format!("{}:{}", json_str(path),json_str(digest)));
    }
    out.push_str("}}");
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sha256_fips_vectors() {
        assert_eq!(hex_digest(b""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
        assert_eq!(hex_digest(b"abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(hex_digest(&vec![b'a';1_000_000]), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
    }
    #[test]
    fn json_escape_controls() {
        assert_eq!(json_str("\"\\\n\u{0000}"), "\"\\\"\\\\\\n\\u0000\"");
    }
}
