//! What runs a model: ONNX Runtime (every machine), or OpenVINO (Intel and AMD processors: about four
//! times faster there, measured 2026-12-01). Both load the libraries the Python packages installed;
//! the pre- and post-processing around them is the same code either way.

use std::path::Path;
use std::sync::Mutex;

use ort::session::Session;
use ort::value::Tensor;

pub enum Runner {
    /// ONNX Runtime; true when the session runs on the NVIDIA GPU.
    Ort(Mutex<Session>, bool),
    /// The compiled model and the requests not in use: several images may run at once.
    OpenVino(Mutex<openvino::CompiledModel>, Mutex<Vec<openvino::InferRequest>>),
}

/// Loaded once per process: the OpenVINO C library and its core.
static OPENVINO: std::sync::OnceLock<Result<Mutex<openvino::Core>, String>> = std::sync::OnceLock::new();

fn openvino_core(library: &Path) -> Result<&'static Mutex<openvino::Core>, String> {
    OPENVINO
        .get_or_init(|| {
            openvino_sys::library::load_from(library.to_path_buf())?;
            openvino::Core::new().map(Mutex::new).map_err(|e| format!("OpenVINO tidak bisa dimulai: {e}"))
        })
        .as_ref()
        .map_err(Clone::clone)
}

/// Two thirds of the processor's threads: the rest keep the desktop moving while pictures are read.
pub fn threads() -> usize {
    (std::thread::available_parallelism().map_or(1, |n| n.get()) * 2 / 3).max(1)
}

impl Runner {
    pub fn ort(session: Session) -> Self {
        Runner::Ort(Mutex::new(session), false)
    }

    pub fn cuda(session: Session) -> Self {
        Runner::Ort(Mutex::new(session), true)
    }

    /// `streams`: 1 reads one image fastest; 3 reads three side by side faster in all (measured on
    /// a 12-thread laptop: one image 343 vs 771 ms, twelve images 4.1 vs 2.5 s).
    pub fn openvino(library: &Path, model: &Path, streams: usize) -> Result<Self, String> {
        let core = openvino_core(library)?;
        let mut core = core.lock().map_err(|_| "OpenVINO terkunci")?;
        let path = model.to_str().ok_or("path model bukan UTF-8")?;
        core.set_property(&openvino::DeviceType::CPU, &openvino::RwPropertyKey::NumStreams, &streams.to_string())
            .map_err(|e| format!("OpenVINO menolak NUM_STREAMS: {e}"))?;
        core.set_property(
            &openvino::DeviceType::CPU,
            &openvino::RwPropertyKey::InferenceNumThreads,
            &threads().to_string(),
        )
        .map_err(|e| format!("OpenVINO menolak INFERENCE_NUM_THREADS: {e}"))?;
        let read =
            core.read_model_from_file(path, "").map_err(|e| format!("OpenVINO tidak bisa membaca {path}: {e}"))?;
        let compiled = core
            .compile_model(&read, openvino::DeviceType::CPU)
            .map_err(|e| format!("OpenVINO tidak bisa menyiapkan {path}: {e}"))?;
        Ok(Runner::OpenVino(Mutex::new(compiled), Mutex::new(Vec::new())))
    }

    /// How many images this runner reads well at once.
    pub fn parallel(&self) -> bool {
        matches!(self, Runner::OpenVino(..))
    }

    pub fn name(&self) -> &'static str {
        match self {
            Runner::Ort(_, true) => "cuda",
            Runner::Ort(_, false) => "onnxruntime",
            Runner::OpenVino(..) => "openvino",
        }
    }

    /// One batch through the model: the input (N, C, H, W) as floats, the first output and its shape.
    pub fn run(&self, input: Vec<f32>, shape: [usize; 4]) -> Result<(Vec<usize>, Vec<f32>), String> {
        match self {
            Runner::Ort(session, _) => {
                let tensor = Tensor::from_array((shape, input)).map_err(|e| e.to_string())?;
                let mut session = session.lock().map_err(|_| "model terkunci")?;
                let outputs = session.run(ort::inputs![tensor]).map_err(|e| e.to_string())?;
                let (out_shape, data) = outputs[0].try_extract_tensor::<f32>().map_err(|e| e.to_string())?;
                Ok((out_shape.iter().map(|&d| d as usize).collect(), data.to_vec()))
            }
            Runner::OpenVino(compiled, idle) => {
                let taken = idle.lock().map_err(|_| "model terkunci")?.pop();
                let mut request = match taken {
                    Some(request) => request,
                    None => compiled
                        .lock()
                        .map_err(|_| "model terkunci")?
                        .create_infer_request()
                        .map_err(|e| e.to_string())?,
                };
                let result = (|| -> Result<(Vec<usize>, Vec<f32>), String> {
                    let dims: Vec<i64> = shape.iter().map(|&d| d as i64).collect();
                    let ov_shape = openvino::Shape::new(&dims).map_err(|e| e.to_string())?;
                    let mut tensor =
                        openvino::Tensor::new(openvino::ElementType::F32, &ov_shape).map_err(|e| e.to_string())?;
                    tensor.get_data_mut::<f32>().map_err(|e| e.to_string())?.copy_from_slice(&input);
                    request.set_input_tensor(&tensor).map_err(|e| e.to_string())?;
                    request.infer().map_err(|e| format!("OpenVINO gagal: {e}"))?;
                    let output = request.get_output_tensor().map_err(|e| e.to_string())?;
                    let out_shape = output
                        .get_shape()
                        .map_err(|e| e.to_string())?
                        .get_dimensions()
                        .iter()
                        .map(|&d| d as usize)
                        .collect();
                    let data = output.get_data::<f32>().map_err(|e| e.to_string())?.to_vec();
                    Ok((out_shape, data))
                })();
                if let Ok(mut idle) = idle.lock() {
                    idle.push(request);
                }
                result
            }
        }
    }
}
