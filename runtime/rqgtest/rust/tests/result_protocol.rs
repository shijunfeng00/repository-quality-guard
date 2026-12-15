use rqgtest::{Batch, Sample, Status, to_result_v1};

fn baseline_batch() -> Batch {
    Batch { status: Status::Pass, invalid_reason: None, samples: vec![
        Sample { index: 0, status: Status::Pass, detail: "matched".into() },
    ] }
}
fn fixture() -> &'static str { concat!(env!("CARGO_MANIFEST_DIR"), "/src/lib.rs") }

#[test]
fn protocol_success_and_actual_source_digest() {
    let j=to_result_v1(&baseline_batch(), "plus", "my-target", &[fixture()]).unwrap();
    assert!(j.contains("\"protocol_version\":\"rqgtest/result/v1\""));
    assert!(j.contains("\"language\":\"rust\""));
    assert!(j.contains("\"succeeded\":true"));
    assert!(j.contains("rustc 1.99.1"));
}
#[test]
fn protocol_preserves_failure_and_invalid_ledgers() {
    let b=Batch { status: Status::Fail, invalid_reason: None, samples: vec![
        Sample { index: 0, status: Status::Pass, detail: "ok".into() },
        Sample { index: 1, status: Status::Fail, detail: "wrong actual".into() },
    ] };
    let j=to_result_v1(&b, "plus", "binary", &[fixture()]).unwrap();
    assert!(j.contains("\"passed\":1,\"total\":2,\"succeeded\":false"));
    assert!(j.contains("\"status\":\"FAIL\""));
    let invalid=Batch { status: Status::Invalid, invalid_reason: Some("limit exhausted".into()), samples: b.samples };
    let j=to_result_v1(&invalid, "plus", "binary", &[fixture()]).unwrap();
    assert!(j.contains("\"invalid\":\"limit exhausted\""));
}
#[test]
fn rejects_missing_and_duplicate_source_and_identity() {
    assert!(to_result_v1(&baseline_batch(), "", "binary", &[fixture()]).is_err());
    assert!(to_result_v1(&baseline_batch(), "plus", "binary", &[] as &[&str]).is_err());
    assert!(to_result_v1(&baseline_batch(), "plus", "binary", &["/no/such/source.rs"]).is_err());
    assert!(to_result_v1(&baseline_batch(), "plus", "binary", &[fixture(),fixture()]).is_err());
}
