use ark_project::app;

#[test]
fn smoke_hello() {
    assert_eq!(app::hello(), "ok");
}
