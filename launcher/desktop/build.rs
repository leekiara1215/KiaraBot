fn main() {
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            "product_action",
            "shell_info",
            "choose_file",
            "open_destination",
            "report_shell_test",
            "report_selftest",
        ]),
    ))
    .expect("failed to build restricted desktop application manifest");
}
