"""Free checks run on the runner before any frame is sent to the vision model."""
from functools import lru_cache

MIN_SCORE = 0.6      # OCR confidence
MIN_HEIGHT = 0.025   # of the frame height; smaller writing is a timestamp or watermark
MIN_LETTERS = 4
MIN_FACE = 0.14      # of the frame width


@lru_cache(maxsize=1)
def tools():
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    faces = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
    if faces.empty():
        raise RuntimeError('The face detector did not load')
    return cv2, RapidOCR(), faces


def readable(boxes, height):
    """True when OCR found writing a viewer would read. Boxes are (corners, text, score)."""
    letters = 0
    for corners, text, score in boxes or []:
        ys = [point[1] for point in corners]
        if float(score) >= MIN_SCORE and max(ys) - min(ys) >= MIN_HEIGHT * height:
            letters += sum(char.isalnum() for char in text)
    return letters >= MIN_LETTERS


def look(path):
    """Return {'text': bool, 'person': bool} for one saved frame."""
    cv2, ocr, faces = tools()
    image = cv2.imread(str(path))
    height, width = image.shape[:2]
    boxes, _ = ocr(image)
    side = int(width * MIN_FACE)
    found = faces.detectMultiScale(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), scaleFactor=1.1, minNeighbors=7,
                                   minSize=(side, side))
    return {'text': readable(boxes, height), 'person': len(found) > 0}
