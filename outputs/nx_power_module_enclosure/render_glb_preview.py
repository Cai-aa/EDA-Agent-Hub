"""Small off-screen VTK preview helper for generated CAD Explorer GLB files."""

import sys

import vtk


def main():
    source, output = sys.argv[1], sys.argv[2]
    reader = vtk.vtkGLTFReader()
    reader.SetFileName(source)
    reader.Update()

    mapper = vtk.vtkCompositePolyDataMapper()
    mapper.SetInputConnection(reader.GetOutputPort())

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(0.20, 0.48, 0.72)
    actor.GetProperty().SetEdgeVisibility(False)

    renderer = vtk.vtkRenderer()
    renderer.SetBackground(0.96, 0.97, 0.99)
    renderer.AddActor(actor)

    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(True)
    window.SetSize(1600, 1100)
    window.AddRenderer(renderer)

    renderer.ResetCamera()
    camera = renderer.GetActiveCamera()
    distance = camera.GetDistance()
    focal = camera.GetFocalPoint()
    direction = (0.60, -0.67, 0.44)
    camera.SetPosition(
        focal[0] + direction[0] * distance,
        focal[1] + direction[1] * distance,
        focal[2] + direction[2] * distance,
    )
    camera.SetViewUp(0.0, 0.0, 1.0)
    camera.Zoom(1.05)
    renderer.ResetCameraClippingRange()

    window.Render()
    capture = vtk.vtkWindowToImageFilter()
    capture.SetInput(window)
    capture.SetScale(1)
    capture.SetInputBufferTypeToRGB()
    capture.ReadFrontBufferOff()
    capture.Update()

    writer = vtk.vtkPNGWriter()
    writer.SetFileName(output)
    writer.SetInputConnection(capture.GetOutputPort())
    writer.Write()


if __name__ == "__main__":
    main()
