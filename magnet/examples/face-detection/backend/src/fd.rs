use std::ops::Deref;

use image::codecs::png::PngEncoder;
use image::{GrayImage, ImageBuffer, ImageEncoder, ImageError, Pixel, Rgb};
use imageproc::drawing::draw_hollow_rect_mut;
use imageproc::rect::Rect;
use rustface::{Detector, FaceInfo, ImageData};

pub fn face_detector(model_path: &str, image_bytes: Vec<u8>) -> anyhow::Result<Vec<u8>> {
    let mut detector = rustface::create_detector(model_path)
        .map_err(|e| anyhow::anyhow!("failed to create detector: {:?}", e))?;
    detector.set_min_face_size(20);
    detector.set_score_thresh(2.0);
    detector.set_pyramid_scale_factor(0.8);
    detector.set_slide_window_step(4, 4);

    let image = image::load_from_memory(&image_bytes)?;
    let mut rgb = image.to_rgb8();
    let faces = detect_faces(&mut *detector, &image.to_luma8());

    for face in faces {
        let bbox = face.bbox();
        let rect = Rect::at(bbox.x(), bbox.y()).of_size(bbox.width(), bbox.height());
        draw_hollow_rect_mut(&mut rgb, rect, Rgb([255, 0, 0]));
    }

    Ok(encode_png(&rgb)?)
}

fn detect_faces(detector: &mut dyn Detector, image: &GrayImage) -> Vec<FaceInfo> {
    let (width, height) = image.dimensions();
    let image = ImageData::new(image, width, height);
    detector.detect(&image)
}

fn encode_png<P, Container>(img: &ImageBuffer<P, Container>) -> Result<Vec<u8>, ImageError>
where
    P: Pixel<Subpixel = u8> + 'static,
    Container: Deref<Target = [P::Subpixel]>,
{
    let mut buf = Vec::new();
    let encoder = PngEncoder::new(&mut buf);
    encoder.write_image(
        img,
        img.width(),
        img.height(),
        image::ExtendedColorType::Rgb8,
    )?;
    Ok(buf)
}
